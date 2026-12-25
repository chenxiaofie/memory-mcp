import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from memory_mcp import sessions
from memory_mcp.sessions import SessionStore

ROOT = Path(__file__).parent.parent


@pytest.fixture
def store(tmp_path):
    return SessionStore(str(tmp_path))


def age(store, episode_id, seconds):
    path = store.sessions_dir / f"{episode_id}.json"
    old = time.time() - seconds
    os.utime(path, (old, old))


def test_two_windows_do_not_mix(store):
    a = store.append("A", "user", "窗口A")
    b = store.append("B", "user", "窗口B")
    a2 = store.append("A", "assistant", "回A")
    assert a["episode_id"] == a2["episode_id"] != b["episode_id"]
    assert [m["content"] for m in store.messages(a["episode_id"])] == ["窗口A", "回A"]


def test_long_conversation_stays_in_one_episode(store):
    """旧版按开始时间算过期，聊得久会被清掉"""
    first = store.append("A", "user", "一")
    age(store, first["episode_id"], sessions.IDLE_SECONDS - 60)
    second = store.append("A", "user", "二")
    age(store, first["episode_id"], sessions.IDLE_SECONDS - 60)
    third = store.append("A", "user", "三")
    assert first["episode_id"] == second["episode_id"] == third["episode_id"]


def test_reply_after_long_idle_is_kept_and_linked(store):
    first = store.append("A", "user", "上午聊车")
    age(store, first["episode_id"], sessions.IDLE_SECONDS + 1)
    later = store.append("A", "user", "下午回来")
    assert later["episode_id"] != first["episode_id"]
    assert later["session_id"] == first["session_id"]
    assert [r["episode"]["id"] for r in store.finished()] == [first["episode_id"]]
    assert len(store.messages(first["episode_id"])) == 1


def test_only_one_archiver_wins(store):
    episode_id = store.append("A", "user", "x")["episode_id"]
    results = []
    threads = [threading.Thread(target=lambda: results.append(store.claim(episode_id))) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(r is not None for r in results) == 1


def test_crashed_archiver_is_recovered(store):
    episode_id = store.append("A", "user", "x")["episode_id"]
    claimed = store.claim(episode_id)
    assert store.finished() == []
    old = time.time() - sessions.CLAIM_TIMEOUT_SECONDS - 1
    os.utime(claimed, (old, old))
    assert [r["episode"]["id"] for r in store.finished()] == [episode_id]


def test_concurrent_processes_keep_every_line(store, tmp_path):
    """Windows 的追加写不是原子的，没有锁时会互相覆盖"""
    code = (
        "import sys; from memory_mcp.sessions import SessionStore; s = SessionStore(sys.argv[1])\n"
        "for i in range(15): s.append(sys.argv[2], 'user', f'{i}' + 'x' * 500)"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    procs = [subprocess.Popen([sys.executable, "-c", code, str(tmp_path), n], env=env) for n in "ABCD"]
    assert [p.wait(timeout=60) for p in procs] == [0] * 4
    lines = [json.loads(line) for line in store.cache_file.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 60
    assert len({m["episode_id"] for m in lines}) == 4


@pytest.mark.parametrize("garbage", ['{"id": "msg_x", "episode_id": "EP", "conte'.encode(), b"\x00" * 200])
def test_crash_mid_write_does_not_damage_later_messages(store, garbage):
    first = store.append("A", "user", "蓝屏前")
    with open(store.cache_file, "ab") as f:
        f.write(garbage.replace(b"EP", first["episode_id"].encode()))
    store.append("A", "user", "重启后")
    assert [m["content"] for m in store.messages(first["episode_id"])] == ["蓝屏前", "重启后"]


def test_inline_code_is_kept():
    assert "前4后6" in sessions.clean_content("设成 `前4后6`\n```py\nx=1\n```")


def run_hook(name, payload, cwd, project=None):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "HOME": str(cwd), "USERPROFILE": str(cwd)}
    env.pop("CLAUDE_PROJECT_DIR", None)
    if project:
        env["CLAUDE_PROJECT_DIR"] = str(project)
    code = (
        f"import sys, memory_mcp.hooks.{name} as h\n"
        "try: h.main()\n"
        "finally: sys.stderr.write('HEAVY' if 'chromadb' in sys.modules else 'light')"
    )
    return subprocess.run(
        [sys.executable, "-c", code], input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        cwd=cwd, env=env, capture_output=True, timeout=20,
    )


def test_hooks_end_to_end_without_loading_chromadb(tmp_path):
    project = tmp_path / "中文项目"
    elsewhere = project / "sub"
    elsewhere.mkdir(parents=True)
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "回复"}]}}, ensure_ascii=False)
        + "\n" + json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use"}]}}) + "\n",
        encoding="utf-8",
    )
    # 会话中途 cd 到子目录，也要记到项目根
    results = [
        run_hook("session_start", {"session_id": "S"}, elsewhere, project),
        run_hook("auto_save", {"session_id": "S", "prompt": "你好"}, elsewhere, project),
        run_hook("save_response", {"session_id": "S", "transcript_path": str(transcript)}, elsewhere, project),
        run_hook("session_end", {"session_id": "S"}, elsewhere, project),
    ]
    assert [(r.returncode, r.stderr) for r in results] == [(0, b"light")] * 4
    assert json.loads(results[1].stdout) == {}
    assert not (elsewhere / ".claude" / "memory").exists()

    store = SessionStore(str(project))
    [record] = store.finished()
    assert [m["content"] for m in store.messages(record["episode"]["id"])] == ["你好", "回复"]

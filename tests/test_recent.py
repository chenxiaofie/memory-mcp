import io
import json
import sys

import pytest

from memory_mcp import recent
from memory_mcp.hooks import session_start
from memory_mcp.sessions import SessionStore


def episode(content, status="done", count=4, date="2026-12-28T01:00:00"):
    return {"content": content, "metadata": {"summary_status": status, "message_count": count, "created_at": date}}


@pytest.fixture
def store(tmp_path):
    return SessionStore(str(tmp_path))


def run_hook(monkeypatch, capsys, project, **hook_input):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    raw = json.dumps({"session_id": "new", **hook_input}).encode("utf-8")
    monkeypatch.setattr(sys, "stdin", type("S", (), {"buffer": io.BytesIO(raw)})())
    with pytest.raises(SystemExit):
        session_start.main()
    return json.loads(capsys.readouterr().out)


def test_latest_summaries_are_given(store):
    recent.save(store.memory_dir, [episode(f"第{i}场") for i in range(5)])
    text = recent.opening(store)
    assert [f"第{i}场" in text for i in range(5)] == [True, True, True, False, False]


def test_one_line_conversations_do_not_crowd_out_real_ones(store):
    recent.save(store.memory_dir, [episode("在吗", "none", 1)] * 3 + [episode("语音对话")])
    text = recent.opening(store)
    assert "语音对话" in text and "在吗" not in text


def test_topic_list_keeps_last_words(store):
    recent.save(store.memory_dir, [episode("标题\n" + "\n".join(f"- 话{i}" for i in range(9)), "pending")])
    text = recent.opening(store)
    assert "话8" in text and "话5" not in text


def test_just_closed_conversation_is_covered(store):
    for i in range(5):
        store.append("A", "user", f"问题{i}")
        store.append("A", "assistant", f"回复{i}")
    store.append("A", "user", "<task-notification>x")
    store.append("A", "user", "[Image #5] ")
    store.end("A")
    text = recent.opening(store)
    assert "回复4" in text and "回复3" not in text
    assert "问题4" in text and "问题1" not in text and "task-notification" not in text and "Image" not in text


def test_size_is_bounded(store):
    recent.save(store.memory_dir, [episode("长" * 5000)] * 9)
    for session in "ABCDE":
        for _ in range(4):
            store.append(session, "user", "话" * 5000)
            store.append(session, "assistant", "答" * 5000)
    assert len(recent.opening(store)) < 2900


def test_hook_only_speaks_in_new_conversations(store, tmp_path, monkeypatch, capsys):
    recent.save(store.memory_dir, [episode("语音对话")])
    for source in ("startup", "clear"):
        output = run_hook(monkeypatch, capsys, tmp_path, source=source)["hookSpecificOutput"]
        assert output["hookEventName"] == "SessionStart" and "语音对话" in output["additionalContext"]
    for source in ("resume", "compact"):
        assert run_hook(monkeypatch, capsys, tmp_path, source=source) == {}


def test_hook_leaves_unused_project_alone(tmp_path, monkeypatch, capsys):
    assert run_hook(monkeypatch, capsys, tmp_path, source="startup") == {}
    assert not (tmp_path / ".claude").exists()


def test_damaged_file_is_ignored(store):
    (store.memory_dir / "recent.json").write_text('[{"da', encoding="utf-8")
    assert recent.opening(store) == ""

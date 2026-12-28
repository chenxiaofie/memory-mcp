import io
import json
import sys
import time

import pytest

from memory_mcp import recall_service
from memory_mcp.hooks import auto_save
from memory_mcp.memory import relevance
from memory_mcp.sessions import SessionStore


def candidate(id, content, score):
    return {"id": id, "content": content, "distance": 1 - score}


def pick(query, *candidates):
    return [c["id"] for c in relevance.pick(query, list(candidates), [c["content"] for c in candidates])]


def test_irrelevant_memories_are_not_offered():
    assert pick("可以", candidate("a", "用户只看美股", 0.21)) == []
    assert pick("高考作文题目", candidate("a", "记忆功能已装好", 0.40)) == []


def test_shared_rare_term_lifts_short_question():
    assert pick("m1那套给我一下", candidate("a", "M1 设置：前4后6", 0.38), candidate("b", "舒适模式像坐船", 0.23)) == ["a"]


def test_common_term_does_not_lift():
    docs = [candidate(str(i), f"Claude 第{i}件事", 0.35) for i in range(10)]
    assert pick("claude", *docs) == []


def test_weaker_matches_are_dropped():
    assert pick("牙", candidate("a", "甲", 0.70), candidate("b", "乙", 0.60), candidate("c", "丙", 0.50)) == ["a", "b"]


def test_ask_reaches_service(tmp_path):
    recall_service.serve(tmp_path, lambda query, exclude: [{"id": query, "content": ",".join(exclude), "date": ""}])
    time.sleep(0.3)
    assert recall_service.ask(tmp_path, "问", ["x"]) == [{"id": "问", "content": "x", "date": ""}]


def test_ask_rejects_wrong_token_and_survives_dead_service(tmp_path):
    recall_service.serve(tmp_path, lambda q, e: [{"id": "secret"}])
    time.sleep(0.3)
    info = next((tmp_path / "services").glob("*.json"))
    data = json.loads(info.read_text(encoding="utf-8"))
    info.write_text(json.dumps({**data, "token": "wrong"}), encoding="utf-8")
    (tmp_path / "services" / "1.json").write_text('{"port": 9, "token": "x"}', encoding="utf-8")
    started = time.monotonic()
    assert recall_service.ask(tmp_path, "q", []) == []
    assert time.monotonic() - started < recall_service.TOTAL_TIMEOUT + 0.5


def test_ask_gives_up_on_slow_service(tmp_path):
    recall_service.serve(tmp_path, lambda q, e: time.sleep(4) or [])
    time.sleep(0.3)
    started = time.monotonic()
    assert recall_service.ask(tmp_path, "q", []) == []
    assert time.monotonic() - started < recall_service.TOTAL_TIMEOUT + 0.5


def run_hook(monkeypatch, capsys, project, prompt):
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(project))
    raw = json.dumps({"session_id": "A", "prompt": prompt}).encode("utf-8")
    monkeypatch.setattr(sys, "stdin", type("S", (), {"buffer": io.BytesIO(raw)})())
    with pytest.raises(SystemExit):
        auto_save.main()
    return json.loads(capsys.readouterr().out)


def test_hook_offers_each_memory_once(tmp_path, monkeypatch, capsys):
    store = {"m": {"id": "m", "content": "M1 前4后6", "date": "2026-12-25"}}
    monkeypatch.setattr(auto_save, "ask", lambda d, q, exclude: [v for k, v in store.items() if k not in exclude])
    first = run_hook(monkeypatch, capsys, tmp_path, "M1 怎么设")
    assert "M1 前4后6" in first["hookSpecificOutput"]["additionalContext"]
    assert run_hook(monkeypatch, capsys, tmp_path, "再说一遍 M1") == {}


def test_hook_saves_message_even_if_recall_breaks(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(auto_save, "ask", lambda *a: 1 / 0)
    monkeypatch.setattr(auto_save, "log_error", lambda *a: None)
    assert run_hook(monkeypatch, capsys, tmp_path, "你好") == {}
    sessions = SessionStore(str(tmp_path))
    assert len(sessions.messages(sessions.current("A")["episode"]["id"])) == 1


def test_resent_message_is_kept_once(tmp_path):
    sessions = SessionStore(str(tmp_path))
    first = sessions.append("A", "user", "报销")
    sessions.append("B", "user", "别的窗口")
    assert sessions.append("A", "user", "报销")["id"] == first["id"]
    sessions.append("A", "assistant", "好")
    assert sessions.append("A", "user", "报销")["id"] != first["id"]

import pytest

from memory_mcp import recent
from memory_mcp.memory import MemoryManager, summarizer
from memory_mcp.vector import store as vector_store


def reply(decisions=(), preferences=(), open_items=()):
    items = lambda xs: [{"text": t, "replaces": list(r)} for t, r in xs]
    return {"title": "标题", "summary": "经过", "decisions": items(decisions),
            "preferences": items(preferences), "open_items": list(open_items)}


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(vector_store, "encode_text", lambda text, timeout=60: [float(len(text)), 1.0, 0.5])
    monkeypatch.setattr(summarizer, "PROVIDER", "claude")
    monkeypatch.setattr(summarizer, "is_enabled", lambda: True)
    return MemoryManager(str(tmp_path / "project"), str(tmp_path / "user"))


def talk(manager, session="A", text="M1 怎么设"):
    episode_id = manager.sessions.append(session, "user", text)["episode_id"]
    manager.sessions.append(session, "assistant", "前4后6")
    manager.sessions.end(session)
    manager.archive_finished()
    return episode_id


def test_summary_and_conclusions_are_saved(manager, monkeypatch):
    monkeypatch.setattr(summarizer, "summarize", lambda *a: reply(
        [("M1 前4后6", [])], [("回答要短", [])], ["等试驾反馈"]))
    episode_id = talk(manager)
    assert "M1 怎么设" in manager.get_episode_detail(episode_id)["content"]  # 总结前就能查到
    assert manager.summarize_pending() == 1
    assert manager.summarize_pending() == 0
    detail = manager.get_episode_detail(episode_id)
    assert detail["metadata"]["title"] == "标题"
    assert "等试驾反馈" in detail["content"]
    assert {e["content"] for e in detail["entities"]} == {"M1 前4后6", "回答要短"}


def test_new_conclusion_replaces_old(manager, monkeypatch):
    monkeypatch.setattr(summarizer, "summarize", lambda *a: reply([("M1 前4后6", [])]))
    talk(manager)
    manager.summarize_pending()

    seen = {}

    def second(messages, known, previous):
        seen.update(known=known, previous=previous)
        return reply([("M1 前3后7", [known[0]["id"], "编造的编号"])])

    monkeypatch.setattr(summarizer, "summarize", second)
    talk(manager, text="改成前3后7")
    manager.summarize_pending()
    assert [k["content"] for k in seen["known"]] == ["M1 前4后6"]
    assert "经过" in seen["previous"]
    assert [d["content"] for d in manager.search_by_type("Decision")] == ["M1 前3后7"]


def test_failure_is_retried_then_given_up(manager, monkeypatch):
    def broken(*args):
        raise RuntimeError("额度用完")

    monkeypatch.setattr(summarizer, "summarize", broken)
    episode_id = talk(manager)
    for _ in range(manager.MAX_SUMMARY_ATTEMPTS):
        with pytest.raises(RuntimeError):
            manager.summarize_pending()
    assert manager.summarize_pending() == 0
    detail = manager.get_episode_detail(episode_id)
    assert detail["metadata"]["summary_status"] == "failed"
    assert "M1 怎么设" in detail["content"]


def test_only_one_service_summarizes(manager, monkeypatch):
    monkeypatch.setattr(summarizer, "summarize", lambda *a: reply())
    talk(manager)
    with manager.sessions.try_exclusive("summarize") as acquired:
        assert acquired
        assert manager.summarize_pending() == 0
    assert manager.summarize_pending() == 1


def test_one_sided_segment_is_not_summarized(manager, monkeypatch):
    monkeypatch.setattr(summarizer, "summarize", lambda *a: pytest.fail("不该调用"))
    manager.sessions.append("A", "user", "在吗")
    manager.sessions.end("A")
    manager.archive_finished()
    assert manager.summarize_pending() == 0


def test_long_transcript_keeps_user_words():
    messages = [{"role": r, "content": c, "timestamp": "2026-12-25T01:00:00"}
                for _ in range(60) for r, c in (("user", "用户原话" * 100), ("assistant", "长" * 8000))]
    prompt = summarizer.build_prompt(messages, [], None)
    assert len(prompt) < summarizer.MAX_TRANSCRIPT_CHARS
    assert prompt.count("用户原话" * 100) == 60


def test_recent_file_follows_summary(manager, monkeypatch):
    monkeypatch.setattr(summarizer, "summarize", lambda *a: reply(open_items=["等试驾反馈"]))
    talk(manager)
    manager.save_recent()
    assert "M1 怎么设" in recent.opening(manager.sessions)
    manager.summarize_pending()
    manager.save_recent()
    assert "等试驾反馈" in recent.opening(manager.sessions)

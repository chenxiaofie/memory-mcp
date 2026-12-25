import pytest

from memory_mcp.memory import MemoryManager
from memory_mcp.vector import store as vector_store


@pytest.fixture
def manager(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(vector_store, "encode_text", lambda text, timeout=60: [float(len(text)), 1.0, 0.5])
    return MemoryManager(str(tmp_path / "project"), str(tmp_path / "user"))


def test_finished_session_is_archived_once(manager):
    episode_id = manager.sessions.append("A", "user", "M1 怎么设")["episode_id"]
    assert manager.archive_finished() == 0
    manager.sessions.end("A")
    assert manager.archive_finished() == 1
    assert manager.archive_finished() == 0
    detail = manager.get_episode_detail(episode_id)
    assert "M1 怎么设" in detail["content"]
    assert len(detail["messages"]) == 1


def test_failed_archive_is_retried(manager, monkeypatch):
    manager.sessions.append("A", "user", "x")
    manager.sessions.end("A")

    def broken(*args, **kwargs):
        raise RuntimeError("encoder down")

    with monkeypatch.context() as m:
        m.setattr(vector_store, "encode_text", broken)
        with pytest.raises(RuntimeError):
            manager.archive_finished()
    assert manager.archive_finished() == 1


def test_segments_of_one_conversation_are_linked(manager):
    first = manager.sessions.append("A", "user", "上段")["episode_id"]
    manager.sessions.end("A")
    second = manager.sessions.append("A", "user", "下段")["episode_id"]
    manager.sessions.end("A")
    manager.sessions.append("B", "user", "别的对话")
    manager.sessions.end("B")
    assert manager.archive_finished() == 3
    assert [e["id"] for e in manager.get_episode_detail(second)["same_session_episodes"]] == [first]


def test_list_returns_newest_even_with_many(manager):
    """旧版先截断再排序，记录一多就看不到最近的"""
    for i in range(30):
        manager.project_store.upsert(
            f"ep_{29 - i:02d}", "x",
            {"type": "Episode", "status": "completed", "created_at": f"2026-01-{i + 1:02d}T00:00:00", "title": "t"},
        )
    listed = manager.list_all_episodes(limit=3)
    assert [e["metadata"]["created_at"][:10] for e in listed] == ["2026-01-30", "2026-01-29", "2026-01-28"]


def test_tools_share_the_hook_session(manager):
    manager.sessions.append("A", "user", "hi")
    current = manager.get_current_episode()
    entity = manager.add_entity("Decision", "用 bge-m3")
    assert entity["metadata"]["episode_id"] == current["id"]
    assert manager.get_current_episode()["entity_ids"] == [entity["id"]]
    assert manager.close_episode("总结")["summary"] == "总结"
    assert manager.get_current_episode() is None
    assert manager.get_stats()["current_episode"] is None

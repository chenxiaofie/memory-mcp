import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from memory_mcp.memory import MemoryManager, summarizer
from memory_mcp.vector import store as vector_store

MESSAGES = [{"role": "user", "content": "用 A 方案", "timestamp": "2026-01-01T00:00:00"}]
GOOD = {"title": "标题", "summary": "经过", "decisions": [{"text": "用 A 方案", "replaces": []}],
        "preferences": [], "open_items": []}


@pytest.fixture
def api(monkeypatch):
    """假的 OpenAI 兼容服务"""
    state = {"content": json.dumps(GOOD), "status": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            state["path"], state["auth"] = self.path, self.headers.get("Authorization")
            state["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(state["status"])
            self.end_headers()
            self.wfile.write(json.dumps({"choices": [{"message": {"content": state["content"]}}]}).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(summarizer, "PROVIDER", "openai")
    monkeypatch.setattr(summarizer, "BASE_URL", f"http://127.0.0.1:{server.server_port}/v1/")
    monkeypatch.setattr(summarizer, "MODEL", "some-model")
    monkeypatch.setattr(summarizer, "API_KEY", "k")
    yield state
    server.shutdown()


def test_openai_compatible_service(api):
    assert summarizer.is_enabled()
    assert summarizer.summarize(MESSAGES, []) == GOOD
    assert (api["path"], api["auth"], api["body"]["model"]) == ("/v1/chat/completions", "Bearer k", "some-model")
    assert "用 A 方案" in api["body"]["messages"][1]["content"]


@pytest.mark.parametrize("wrap", ["```json\n%s\n```", "<think>先想 {一下}</think>\n%s", "好的：%s"])
def test_json_inside_extra_text(api, wrap):
    api["content"] = wrap % json.dumps(GOOD)
    assert summarizer.summarize(MESSAGES, []) == GOOD


def test_loose_format_is_accepted(api):
    api["content"] = json.dumps({"title": "标题", "summary": "经过", "decisions": ["用 A 方案", 3]})
    assert summarizer.summarize(MESSAGES, []) == GOOD


def test_errors_are_reported(api):
    api["content"] = "抱歉，我不能"
    with pytest.raises(RuntimeError, match="没有返回 JSON"):
        summarizer.summarize(MESSAGES, [])
    api["content"] = "{}"
    with pytest.raises(RuntimeError, match="格式不对"):
        summarizer.summarize(MESSAGES, [])
    api["status"] = 401
    with pytest.raises(RuntimeError, match="401"):
        summarizer.summarize(MESSAGES, [])


def test_bad_config_is_explained(monkeypatch):
    for provider, hint in (("openai", "BASE_URL"), ("gemini", "不认识")):
        monkeypatch.setattr(summarizer, "PROVIDER", provider)
        monkeypatch.setattr(summarizer, "BASE_URL", "")
        assert not summarizer.is_enabled()
        assert hint in summarizer.config_problem()


def test_off_leaves_no_backlog(tmp_path, monkeypatch):
    """关着的时候聊的，以后打开也不会一口气全发出去"""
    monkeypatch.setattr(vector_store, "encode_text", lambda text, timeout=60: [1.0, 1.0, 0.5])
    monkeypatch.setattr(summarizer, "PROVIDER", "off")
    manager = MemoryManager(str(tmp_path / "project"), str(tmp_path / "user"))
    episode_id = manager.sessions.append("A", "user", "x")["episode_id"]
    manager.sessions.append("A", "assistant", "y")
    manager.sessions.end("A")
    manager.archive_finished()
    assert manager.get_episode_detail(episode_id)["metadata"]["summary_status"] == "none"

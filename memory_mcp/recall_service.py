"""
让 hook 能用上 MCP 服务里已加载好的向量模型

hook 每次都是新进程，自己加载模型要十几秒，所以改为向常驻服务提问。
服务只监听本机，端口和口令写在 <memory>/services/<pid>.json，并定期刷新修改时间；
太久没刷新的说明服务已退出，hook 会忽略。
"""

import json
import os
import secrets
import socket
import socketserver
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List

HEARTBEAT_SECONDS = 30
STALE_SECONDS = 100
CONNECT_TIMEOUT = 0.3
TOTAL_TIMEOUT = 1.5  # 找不到就算了，不能让用户等
MAX_REQUEST_BYTES = 256 * 1024


def _services_dir(memory_dir: Path) -> Path:
    return memory_dir / "services"


def serve(memory_dir: Path, handler: Callable[[str, List[str]], List[Dict]]):
    """在后台线程里运行。handler(问题, 排除的编号) 返回相关记忆"""
    token = secrets.token_hex(16)

    class Handler(socketserver.StreamRequestHandler):
        timeout = 5

        def handle(self):
            try:
                request = json.loads(self.rfile.readline(MAX_REQUEST_BYTES))
                if not secrets.compare_digest(str(request.get("token")), token):
                    return
                reply = handler(request["query"], request["exclude"])
                self.wfile.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
            except (OSError, ValueError, KeyError):
                pass  # hook 等不及先走了，或请求不完整
            except Exception as e:
                print(f"[memory-mcp] Recall error: {e}", file=sys.stderr)

    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True, name="recall").start()

    directory = _services_dir(memory_dir)
    directory.mkdir(parents=True, exist_ok=True)
    info = directory / f"{os.getpid()}.json"
    content = json.dumps({"port": server.server_address[1], "token": token})

    def heartbeat():
        while True:
            try:
                info.write_text(content, encoding="utf-8")
                for other in directory.glob("*.json"):
                    if time.time() - other.stat().st_mtime > STALE_SECONDS:
                        other.unlink()
            except OSError:
                pass
            time.sleep(HEARTBEAT_SECONDS)

    threading.Thread(target=heartbeat, daemon=True, name="recall-heartbeat").start()


def ask(memory_dir: Path, query: str, exclude: List[str]) -> List[Dict]:
    """由 hook 调用。没有可用的服务或超时都返回空列表"""
    deadline = time.monotonic() + TOTAL_TIMEOUT
    services = []
    for path in _services_dir(memory_dir).glob("*.json"):
        try:
            age = time.time() - path.stat().st_mtime
            if age <= STALE_SECONDS:
                services.append((age, json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            continue

    for _, service in sorted(services, key=lambda s: s[0]):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        try:
            with socket.create_connection(("127.0.0.1", service["port"]), min(CONNECT_TIMEOUT, remaining)) as conn:
                conn.settimeout(max(0.05, deadline - time.monotonic()))
                request = {"token": service["token"], "query": query, "exclude": exclude}
                conn.sendall(json.dumps(request).encode("utf-8") + b"\n")
                with conn.makefile("rb") as f:
                    line = f.readline()
                if line:
                    return json.loads(line)
        except (OSError, ValueError, KeyError):
            continue
    return []

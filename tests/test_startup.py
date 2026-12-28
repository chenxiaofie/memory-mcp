import os
import subprocess
import sys
import threading
import time

import pytest

HEAVY = ("chromadb", "numpy", "torch", "sentence_transformers", "huggingface_hub")


def run_python(code, **kwargs):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    return subprocess.Popen([sys.executable, "-c", code], env=env, text=True, encoding="utf-8",
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, **kwargs)


def test_server_import_stays_light():
    """这些库每个都要一秒以上，在开头加载会拖慢每次打开"""
    out, _ = run_python(
        f"import sys, memory_mcp.server; print([m for m in {HEAVY} if m in sys.modules])"
    ).communicate(timeout=60)
    assert out.strip() == "[]"


@pytest.mark.skipif(sys.platform != "win32", reason="只有 Windows 有这个问题")
def test_loading_dll_does_not_wait_for_next_message():
    process = run_python("""
import threading
from memory_mcp.server import private_stdin

stdin = private_stdin()

def load():
    import numpy
    print("loaded", flush=True)

threading.Timer(0.5, load).start()  # 等主线程先读起来
print("got", stdin.readline().strip(), flush=True)
""")
    lines = []
    reader = threading.Thread(target=lambda: lines.extend(process.stdout), daemon=True)
    reader.start()
    try:
        deadline = time.monotonic() + 45
        while not lines and time.monotonic() < deadline:
            time.sleep(0.05)
        assert lines == ["loaded\n"]  # 还没发任何消息就加载完了
        process.stdin.write("你好\n")
        process.stdin.flush()
        reader.join(10)
        assert lines[1:] == ["got 你好\n"]
    finally:
        process.kill()

"""hook 公用部分。hook 里不能引入 MemoryManager / chromadb：光加载就要 2 秒以上"""

import io
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Dict

LOG_FILE = Path.home() / ".claude" / "memory" / "hook_debug.log"


def read_hook_input() -> Dict:
    raw = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8", errors="replace").read()
    return json.loads(raw) if raw.strip() else {}


def log_error(hook: str, error: Exception):
    """hook 出错不能打断对话，但要留下记录"""
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] [{hook}] {type(error).__name__}: {error}\n")
    except OSError:
        pass

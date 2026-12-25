#!/usr/bin/env python
"""保存 Claude 的回复，由 Stop hook 调用。只写文件，不加载向量库"""

import json
import os
import sys

from memory_mcp.hooks._common import log_error, read_hook_input
from memory_mcp.sessions import SessionStore, resolve_project_path

# 长会话的 transcript 可达上百 MB，只读末尾
TAIL_BYTES = 2 * 1024 * 1024


def last_assistant_text(transcript_path: str) -> str:
    """transcript 末尾最后一条带文字的 assistant 消息"""
    if not transcript_path or not os.path.exists(transcript_path):
        return ""
    with open(transcript_path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        f.seek(max(0, size - TAIL_BYTES))
        lines = f.read().decode("utf-8", errors="replace").splitlines()

    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # 开头可能是半行
        if not isinstance(entry, dict) or entry.get("type") != "assistant":
            continue
        content = entry.get("message", {}).get("content", [])
        if isinstance(content, str):
            content = [content]
        parts = [
            part if isinstance(part, str) else part.get("text", "")
            for part in content
            if isinstance(part, str) or part.get("type") == "text"
        ]
        text = "\n".join(p for p in parts if p)
        if text:
            return text
    return ""


def main():
    try:
        hook_input = read_hook_input()
        text = hook_input.get("last_assistant_message") or last_assistant_text(
            hook_input.get("transcript_path", "")
        )
        if text.strip():
            store = SessionStore(resolve_project_path(hook_input))
            store.append(hook_input.get("session_id") or "unknown", "assistant", text)
    except Exception as e:
        log_error("Stop", e)
    sys.exit(0)


if __name__ == "__main__":
    main()

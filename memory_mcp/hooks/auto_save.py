#!/usr/bin/env python
"""保存用户消息，由 UserPromptSubmit hook 调用。只写文件，不加载向量库"""

import sys

from memory_mcp.hooks._common import log_error, read_hook_input
from memory_mcp.sessions import SessionStore, resolve_project_path


def main():
    try:
        hook_input = read_hook_input()
        prompt = hook_input.get("prompt", "")
        if prompt.strip():
            store = SessionStore(resolve_project_path(hook_input))
            store.append(hook_input.get("session_id") or "unknown", "user", prompt)
    except Exception as e:
        log_error("UserPromptSubmit", e)
    print("{}")
    sys.exit(0)


if __name__ == "__main__":
    main()

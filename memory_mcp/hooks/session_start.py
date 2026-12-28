#!/usr/bin/env python
"""新对话开场带入最近几次对话。由 SessionStart hook 调用，不加载向量库"""

import json
import sys
from pathlib import Path

from memory_mcp import recent
from memory_mcp.hooks._common import log_error, read_hook_input
from memory_mcp.sessions import SessionStore, resolve_project_path


def main():
    output = {}
    try:
        hook_input = read_hook_input()
        project = resolve_project_path(hook_input)
        # resume 和 compact 本来就带着之前的内容；没用过记忆的项目不建目录
        is_new = hook_input.get("source", "startup") in ("startup", "clear")
        if is_new and (Path(project) / ".claude" / "memory").is_dir():
            text = recent.opening(SessionStore(project))
            if text:
                output = {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}
    except Exception as e:
        log_error("SessionStart", e)
    print(json.dumps(output))  # 默认转成 ASCII，不受控制台编码影响
    sys.exit(0)


if __name__ == "__main__":
    main()

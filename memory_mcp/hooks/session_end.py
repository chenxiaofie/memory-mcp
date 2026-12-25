#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
标记会话结束，由 SessionEnd hook 调用。

归档需要向量模型，由 MCP 服务完成；本会话的服务会随之退出，
所以通常在下次打开该项目时归档。
"""

import sys
import json
from datetime import datetime
from pathlib import Path

from memory_mcp.hooks._common import LOG_FILE, log_error, read_hook_input
from memory_mcp.sessions import SessionStore, resolve_project_path

def log(message: str):
    """写入调试日志"""
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"[{datetime.now().isoformat()}] [SessionEnd] {message}\n")
    except:
        pass


def remove_project_trust(project_path: str):
    """
    移除当前项目的 hasTrustDialogAccepted 状态
    这样下次打开该项目时会重新弹出信任确认对话框
    """
    try:
        claude_json = Path.home() / ".claude.json"
        if not claude_json.exists():
            return

        with open(claude_json, 'r', encoding='utf-8') as f:
            data = json.load(f)

        projects = data.get('projects', {})

        # .claude.json 中 key 使用正斜杠格式，os.getcwd() 返回反斜杠
        project_key = project_path.replace('\\', '/')

        if project_key not in projects:
            log(f"项目 {project_key} 不在 .claude.json 中，跳过")
            return

        project_data = projects[project_key]
        if 'hasTrustDialogAccepted' not in project_data:
            log(f"项目 {project_key} 没有 hasTrustDialogAccepted，跳过")
            return

        del project_data['hasTrustDialogAccepted']

        with open(claude_json, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2, ensure_ascii=False)

        log(f"已移除项目 {project_key} 的 hasTrustDialogAccepted")
    except Exception as e:
        log(f"移除信任状态失败: {e}")


def main():
    hook_input = {}
    try:
        hook_input = read_hook_input()
        store = SessionStore(resolve_project_path(hook_input))
        store.end(hook_input.get("session_id") or "unknown", hook_input.get("reason", "session_end"))
    except Exception as e:
        log_error("SessionEnd", e)

    # 移除当前项目的信任状态，下次启动时重新确认
    remove_project_trust(resolve_project_path(hook_input))
    sys.exit(0)


if __name__ == "__main__":
    main()

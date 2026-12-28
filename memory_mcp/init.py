#!/usr/bin/env python
"""
初始化命令：预下载向量模型
安装后运行一次即可：memory-mcp-init
"""

import sys


def main():
    from .vector._bert import BertEncoder, locate
    from .vector.store import MODEL_NAME

    print(f"[memory-mcp-init] Downloading model: {MODEL_NAME}")
    print("[memory-mcp-init] This may take a few minutes on first run...")

    try:
        BertEncoder(locate(MODEL_NAME)).encode("test")  # 验证模型可用
        print("[memory-mcp-init] Model ready!")
    except Exception as e:
        print(f"[memory-mcp-init] Failed: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()

"""
编码器工作进程

独立运行，通过 stdin/stdout 的 JSON 行与主进程通信。
协议：
  - 工作进程就绪时发送: {"status": "ready"}
  - 主进程发送: {"text": "..."}
  - 工作进程返回: {"vector": [...]}
  - 错误时返回: {"error": "..."}
"""
import json
import os
import sys


def reply(message):
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def main():
    os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    try:
        from _bert import BertEncoder, locate  # 同目录；不走包导入，免得带上主进程那些库

        encoder = BertEncoder(locate(sys.argv[1]))
    except Exception as e:
        reply({"error": f"model load failed: {e}"})
        return
    reply({"status": "ready"})

    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            reply({"vector": encoder.encode(json.loads(line)["text"])})
        except Exception as e:
            reply({"error": str(e)})


if __name__ == "__main__":
    main()

#!/usr/bin/env python
"""
SessionStart hook。

情景在第一条消息到来时才创建，所以这里不需要做事；
保留入口点是为了不破坏用户现有的 hooks 配置。
"""

import sys


def main():
    sys.exit(0)


if __name__ == "__main__":
    main()

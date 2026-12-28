# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- 情景归档后可由大模型写总结（默认关闭），并把决定和喜好拆成单条结论；新结论会让被推翻的旧结论失效。
  `MEMORY_MCP_SUMMARY` 设为 `claude` 用本机 Claude 账号，设为 `openai` 用任何兼容 OpenAI 接口的服务

- 自动想起：用户说话时，hook 向常驻服务查询相关记忆并附给 Claude；不够相关的不给，同一段对话不重复给

- 新对话开场自动带入最近 3 段总结和没做完的事；刚关掉、还没总结的对话先带用户最后几句话和助手最后的回复

### Fixed

- 新安装会装上不兼容的 `mcp` 2.x，服务无法启动；限制为 2.0 以下
- 打断后原样重发的消息被记两遍
- 关闭 Claude Code 时，服务要 2 到 5 秒才退出
- 会话刚开始几秒就被误判为已关闭，后续消息丢失归属
- `UserPromptSubmit` hook 加载 chromadb 时可能超时
- 同一项目开多个窗口时，会话互相混入或覆盖
- 会话超过 30 分钟会被当作过期清掉，且不归档
- 会话中途切换目录后，消息被记到错误的位置
- 记录较多时 `memory_list_episodes` 看不到最近的情景

### Changed

- 向量模型改用 numpy 直接推理，不再依赖 sentence-transformers 和 torch：启动从十几秒到几十秒降到几秒，
  内存减半，安装包小得多。模型和计算结果不变，已有的记忆库照常使用
- hook 只追加文件；归档改由 MCP 服务在后台完成
- 同一场对话的多个情景通过 `session_id` 关联
- 消息保留行内代码，长度上限由 2000 提到 8000

### Removed

- `memory-mcp-monitor` 及监控进程
- hook 中的关键词实体检测和自动检索（后者因编码器来不及就绪，实际从未生效，已由新的自动想起取代）

## [0.2.0] - 2026-02-12

### Added

- Hook 脚本打包为 pip CLI 入口点，`pip install` 后直接可用：
  - `memory-mcp-session-start`
  - `memory-mcp-auto-save`
  - `memory-mcp-save-response`
  - `memory-mcp-session-end`
  - `memory-mcp-monitor`
- 新增 `src/hooks/` 包，所有 hook 脚本移入包内
- 根目录 hook 脚本改为向后兼容的薄包装器

### Changed

- Hook 日志文件 (`hook_debug.log`) 改为写入 `~/.claude/memory/`（用户级，始终可写）
- `session_start.py` 查找监控脚本时优先使用 `shutil.which("memory-mcp-monitor")`
- README 的 Hooks 配置文档简化为入口点命令方式

## [0.1.3] - 2026-02-12

### Added

- 注册 MCP 官方注册表 (`io.github.chenxiaofie/memory-mcp`)
- 添加 `server.json` 配置文件

## [0.1.2] - 2026-02-12

### Added

- GitHub Actions 自动发布到 PyPI（push tag 触发）
- README 添加 PyPI 版本、Python 版本、License 徽章

### Changed

- 更新 README hooks 配置文档

## [0.1.0] - 2026-02-06

### Added

- 初始版本发布
- 实现了情景记忆 (Episodes) 功能
- 实现了实体记忆 (Entities) 功能
- 支持用户级和项目级双层存储
- 实现了实时缓存和语义检索功能
- 提供了 4 个自动化 hooks 实现会话生命周期管理
- 支持中英文文档

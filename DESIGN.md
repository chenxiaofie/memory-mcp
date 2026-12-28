# Memory MCP 设计报告

> 情景+实体记忆模式 | 为 Claude Code 提供持久化上下文管理

[TOC]

---

## 修订记录

| 编号 | 版本 | 修订人 | 修订内容 | 日期 |
|:----|:-----|:------:|:--------|:-----|
| 001 | 1.0 | 陈佳俊 | 创建全文 | 2026-01-26 |
| 002 | 1.1 | 陈佳俊 | 新增日志管理功能、编码器进程隔离优化 | 2026-01-27 |
| 003 | 1.2 | 陈佳俊 | 编码器改用 subprocess.Popen 独立工作进程方案 | 2026-02-08 |
| 004 | 1.3 | 陈佳俊 | SessionStart Hook 轻量化，移除 MemoryManager/chromadb 依赖 | 2026-02-12 |

---

## 1. 设计背景

### 1.1 问题描述

Claude Code 存在**上下文丢失问题**：

- 每次新会话，之前的对话上下文丢失
- 需要重复解释项目背景、技术决策、个人偏好
- 历史决策无法追溯，容易产生不一致的建议
- 跨项目的通用知识无法复用

### 1.2 设计目标

1. **持久化记忆** - 对话结束后，关键信息不丢失
2. **智能检索** - 根据当前对话检索相关历史记忆
3. **结构化知识** - 提炼决策、架构等结构化实体
4. **分层存储** - 用户级跨项目共享，项目级隔离

---

## 2. 记忆模型

### 2.1 情景+实体模式

选择 **情景+实体模式** 而非三层记忆模型，因为更适合开发场景。

```
┌─────────────────────────────────────────────────────────────────┐
│                        Memory MCP                                │
├────────────────────────────┬────────────────────────────────────┤
│      情景层 (Episodes)      │         实体层 (Entities)           │
├────────────────────────────┼────────────────────────────────────┤
│ • 一段完整的开发会话        │ • 从对话中提炼的结构化知识          │
│ • 过程记录                  │ • 结论/知识点                       │
│ • 有开始和结束              │ • 长期有效，跨情景复用              │
│ • 关闭时生成摘要并归档      │ • 可废弃/更新                       │
├────────────────────────────┼────────────────────────────────────┤
│ 存储：项目级                │ 存储：用户级 + 项目级               │
└────────────────────────────┴────────────────────────────────────┘

情景 = 记录"发生了什么"（过程）
实体 = 记录"得出了什么结论"（知识）
```

### 2.2 存储分层

```
用户级 (~/.claude-memory/)           项目级 ({project}/.claude/memory/)
├── user_db/                         ├── project_db/
│   └── chroma.sqlite3               │   └── chroma.sqlite3
│                                    ├── message_cache.jsonl
│                                    ├── sessions/
│                                    └── pending_entities.json
│
├── Preference (个人偏好)             ├── Decision (项目决策)
├── Concept (概念理解)                ├── Episode (开发情景)
└── Habit (工作习惯)                  ├── File (文件说明)
                                     └── Architecture (架构设计)
```

### 2.3 实体类型说明

| 类型 | 级别 | 说明 | 示例 |
|------|------|------|------|
| **Decision** | 项目级 | 本项目的技术决策 | "本项目采用 JWT 认证" |
| **Architecture** | 项目级 | 本项目的架构设计 | "采用分层架构" |
| **File** | 项目级 | 重要文件说明 | "auth.ts 处理认证逻辑" |
| **Preference** | 用户级 | 个人风格偏好 | "偏好 TypeScript" |
| **Concept** | 用户级 | 概念理解 | "JWT 是无状态认证方案" |
| **Habit** | 用户级 | 工作习惯 | "习惯先写测试" |

**注意**：用户偏好和项目决策可以不同（我喜欢 JWT，但这个项目用 Session），两者都是有用的上下文信息。

---

## 3. 实现架构

### 3.1 Hook 只记录，服务负责归档

Hook 每次都是新进程，加载 chromadb 就要 2 秒以上，向量模型更是来不及就绪，所以只追加文件。
需要向量模型的归档交给常驻的 MCP 服务。

| Hook | 脚本 | 功能 |
|------|------|------|
| `SessionStart` | `session_start.py` | 新对话开场带入最近几次对话（读 `recent.json`，由服务写好） |
| `UserPromptSubmit` | `auto_save.py` | 保存用户消息 |
| `Stop` | `save_response.py` | 保存 Claude 回复 |
| `SessionEnd` | `session_end.py` | 标记情景结束 + 移除项目信任状态 |

**原则**：hook 不能引入 `MemoryManager` 或 `chromadb`，`tests/test_sessions.py` 会检查。

### 3.2 情景的开始和结束

- 每个 Claude 会话有自己的情景，同一项目开多个窗口互不影响
- 第一条消息到来时创建；会话结束，或闲置满 1 小时后可归档
- 闲置后再说话会另开一段，各段的 `session_id` 相同，`memory_get_episode_detail` 会列出同场的其他段
- 终端被强制关闭时没有 SessionEnd，靠闲置规则归档，不需要监控进程

### 3.3 归档

MCP 服务在编码器就绪后每分钟检查一次 `sessions/`：

1. 把 `ep_x.json` 改名为 `ep_x.claimed` 占用（原子操作，多个服务只有一个成功）
2. 从 `message_cache.jsonl` 取出该情景的消息，生成摘要，写入向量库
3. 成功则删除占用文件；失败则放回，下次重试；进程中途退出则 10 分钟后自动放回

本会话的服务会随会话一起退出，所以通常在下次打开该项目时归档。

归档分两步：先存用户说过的话题（立即可查，`summary_status=pending`），若开启了总结，再由另一个线程调用大模型补上。
失败隔 30 分钟重试，5 次后放弃，话题列表保留。写总结的 claude 不带工具、hook 和 MCP，否则会被自己记录。
自动想起：hook 是新进程，看不到服务里加载好的模型，所以通过本机端口提问（`recall_service.py`），
由 `relevance.py` 按及格线筛选。及格线是按当前向量模型校准的，换模型后要重新校准。

每条结论单独存为实体：向量模型只读前 128 个 token，整篇总结里靠后的内容搜不到。

---

## 4. 核心流程详解

### 4.1 记忆检索与注入

检索的是**历史记忆**（已归档的情景 + 已保存的实体），不是当前会话内容。

```
用户: "登录功能怎么实现？"
         │
         ▼
┌─────────────────────────────────────────────────────────────────┐
│ auto_save.py                                                    │
│                                                                 │
│  1. 保存用户消息到当前情景                                       │
│                                                                 │
│  2. 用消息内容检索向量库                                         │
│     manager.recall("登录功能怎么实现？")                         │
│         │                                                       │
│         ▼                                                       │
│     ┌─────────────────────────────────────┐                    │
│     │ 向量库中可检索的内容：               │                    │
│     │ • 已归档的历史情景 (completed)       │                    │
│     │ • 已保存的实体 (Decision, etc.)     │                    │
│     │                                     │                    │
│     │ 当前情景 (active) 不参与检索        │                    │
│     └─────────────────────────────────────┘                    │
│         │                                                       │
│         ▼                                                       │
│     返回相关的 episodes + entities                              │
│                                                                 │
│  3. 拼接成 additionalContext，注入给 Claude                     │
└─────────────────────────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────────────┐
│ Claude 看到的上下文:                                            │
│                                                                 │
│ 【相关情景记忆】                                                 │
│ - 之前讨论过登录方案，选择了 JWT...                              │
│                                                                 │
│ 【相关知识/决策】                                                │
│ - [Decision] 本项目采用 JWT + Redis                             │
│ - [Preference] 用户偏好 TypeScript                              │
│                                                                 │
│ 用户消息: "登录功能怎么实现？"                                   │
└─────────────────────────────────────────────────────────────────┘
```

### 4.2 实体检测与保存（仅用户消息）

```
用户消息进入系统
         │
         ▼
┌─────────────────────────────────────┐
│ 实体检测 (_detect_candidates)        │
│ • 正则模式匹配 → 置信度 +0.2        │
│ • 关键词匹配 → 基础置信度            │
└─────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────┐
│ 置信度判断（阈值 0.85）              │
│ • ≥ 0.85 → 自动保存为实体            │
│ • < 0.85 → 加入 pending 待确认       │
└─────────────────────────────────────┘

注：只检测用户消息，不检测 Claude 回复。
    实体代表用户的决策/偏好，不是 Claude 的建议。
```

### 4.3 情景生命周期

```
┌─────────────┐      ┌─────────────┐      ┌─────────────┐
│   创建      │ ──▶  │   活跃      │ ──▶  │   归档      │
│ SessionStart│      │  active     │      │ SessionEnd  │
└─────────────┘      └─────────────┘      └─────────────┘
                           │
                     • 消息不断保存
                     • 实体不断检测
                           │
                           ▼
                     会话结束时
                     生成摘要
                     存入向量库
                     可被检索
```

---

## 5. MCP 工具（Claude 可主动调用）

除了 Hooks 自动化，Claude 也可以主动调用 MCP 工具：

### 5.1 情景管理

| 工具 | 说明 |
|------|------|
| `memory_start_episode` | 手动开始新情景 |
| `memory_close_episode` | 手动关闭情景 |
| `memory_get_current_episode` | 获取当前活跃情景 |

### 5.2 实体管理

| 工具 | 说明 |
|------|------|
| `memory_add_entity` | 手动添加实体 |
| `memory_confirm_entity` | 确认待确认的候选 |
| `memory_reject_candidate` | 拒绝误判的候选 |
| `memory_deprecate_entity` | 废弃过时的实体 |
| `memory_get_pending` | 获取待确认列表 |

### 5.3 检索

| 工具 | 说明 |
|------|------|
| `memory_recall` | 综合检索（情景 + 实体） |
| `memory_search_by_type` | 按类型检索实体 |
| `memory_get_episode_detail` | 获取情景详情 |

### 5.4 日志管理

| 工具 | 说明 |
|------|------|
| `memory_clear_cache` | 清空消息缓存日志（需 confirm=true） |
| `memory_cleanup_messages` | 清理超过 N 天的旧消息（默认 7 天） |
| `memory_list_episodes` | 列出所有历史情景（按时间排序，不依赖语义搜索） |

### 5.5 其他

| 工具 | 说明 |
|------|------|
| `memory_cache_message` | 手动缓存消息 |
| `memory_stats` | 获取统计信息（含编码器状态） |
| `memory_encoder_status` | 查询向量编码器状态和可用操作 |

---

## 6. 数据结构

### 6.1 情景 (Episode)

```json
{
  "id": "ep_a1b2c3d4",
  "title": "tcwyirs-ui 开发会话 01-26 14:30",
  "tags": ["auto", "session", "tcwyirs-ui"],
  "status": "active | completed",
  "created_at": "2026-01-26T14:30:00",
  "closed_at": "2026-01-26T16:00:00",
  "entity_ids": ["ent_x1", "ent_x2"],
  "summary": "讨论了登录功能实现..."
}
```

### 6.2 未归档情景 (sessions/ep_xxx.json)

```json
{
  "session_id": "Claude 会话 ID",
  "episode": {
    "id": "ep_a1b2c3d4",
    "title": "tcwyirs-ui 开发会话 01-26 14:30",
    "tags": ["auto", "session", "tcwyirs-ui"],
    "status": "active",
    "created_at": "2026-01-26T14:30:00",
    "entity_ids": []
  },
  "ended_at": "2026-01-26T15:10:00",
  "end_reason": "prompt_input_exit"
}
```

文件修改时间就是最后活动时间；`ended_at` 只在结束后才有。

### 6.3 实体 (Entity)

```json
{
  "id": "ent_x1y2z3",
  "type": "Decision",
  "content": "本项目采用 JWT + Redis 实现登录认证",
  "status": "active | deprecated",
  "reason": "考虑分布式部署需求",
  "episode_id": "ep_a1b2c3d4",
  "created_at": "2026-01-26T14:35:00"
}
```

### 6.4 消息 (Message)

```json
{
  "id": "msg_m1n2o3",
  "role": "user | assistant",
  "content": "登录功能怎么实现？[代码块已省略]",
  "episode_id": "ep_a1b2c3d4",
  "timestamp": "2026-01-26T14:32:00"
}
```

### 6.5 待确认候选 (Candidate)

```json
{
  "id": "cand_c1d2e3",
  "type": "Decision",
  "extracted_content": "采用 JWT 方案",
  "source_snippet": "我决定采用 JWT 方案来...",
  "confidence": 0.72,
  "status": "pending",
  "detection_method": "pattern | keyword",
  "detected_at": "2026-01-26T14:35:00"
}
```

---

## 7. 向量化方案

| 项目 | 值 |
|------|-----|
| **库** | 无，用 `numpy` 直接推理（`vector/_bert.py`），分词用 `tokenizers` |
| **模型** | `paraphrase-multilingual-MiniLM-L12-v2` |
| **向量维度** | 384 维 |
| **语言支持** | 50+ 语言（含中文） |
| **存储** | ChromaDB |
| **运行位置** | 本地 |

### 消息清理

存储前清理消息内容：
- 去除代码块 → `[代码块已省略]`
- 去除行内代码 → `[代码]`
- 截断长度 → 最大 2000 字符

### 编码器加载优化

向量编码器（SentenceTransformer）首次加载需要 10-30 秒。为避免阻塞服务，采用 **subprocess.Popen 独立工作进程** 策略：

```
┌─────────────────────────────────────────────────────────────────┐
│              编码器加载优化流程（v3 - Popen 工作进程）            │
├─────────────────────────────────────────────────────────────────┤
│                                                                 │
│  服务启动                                                        │
│     │                                                           │
│     ├── 主进程：asyncio 事件循环（处理 MCP 请求）                 │
│     │   └── 后台线程同时打开 ChromaDB                           │
│     │   └── 不需要编码器的操作立即可用 ✓                         │
│     │   └── 不受 GIL 阻塞，响应迅速                              │
│     │                                                           │
│     └── 后台线程调用 _start_worker()                             │
│         └── subprocess.Popen 启动 _encoder_worker.py            │
│         └── 显式创建 stdin/stdout PIPE（不继承 MCP stdio）       │
│         └── 工作进程加载模型（numpy，约 2 秒）                   │
│         └── 发送 {"status": "ready"} 表示就绪                    │
│         └── 之后通过 JSON 行协议处理编码请求                     │
│                                                                 │
│  通信协议（JSON Lines over stdin/stdout PIPE）：                  │
│     请求: {"text": "..."}                                        │
│     响应: {"vector": [...]} 或 {"error": "..."}                  │
│                                                                 │
└─────────────────────────────────────────────────────────────────┘
```

**方案演进历史：**

| 版本 | 方案 | 问题 |
|------|------|------|
| v1 | 后台线程加载模型 | GIL 阻塞：模型加载时主线程无法响应 MCP 请求 |
| v2 | `ProcessPoolExecutor(spawn)` | MCP stdio 管道继承：子进程在 Windows MCP 环境下卡死在 multiprocessing bootstrap 阶段 |
| v3 | `subprocess.Popen` + 独立工作脚本 | 每次打开都要加载 torch 等库，十几秒到几十秒 |
| **v4** | **工作进程内改用 numpy 推理** | **当前方案** |

**为什么不用 sentence-transformers：** 模型本身读进来不到 2 秒，其余时间都在加载 torch 和 transformers。
推理只需要一百来行 numpy，结果与它一致（`tests/test_bert.py` 有它算出的参考值）。
只支持平均池化的 BERT 类模型，换别的结构要改 `_bert.py`。

**Windows 上的标准输入：** 主线程读 MCP 管道时，别的线程加载 numpy、chromadb 这类 DLL 会卡住，
所以服务启动时先把标准输入换到私有句柄上（`server.private_stdin`）。

**独立工作进程的好处：**
- 显式创建新的 stdin/stdout PIPE，完全不继承 MCP 的 stdio 管道
- 工作进程是普通 Python 脚本（`_encoder_worker.py`），无 multiprocessing 框架开销
- 通过简单的 JSON Lines 协议通信，可靠且易于调试
- Windows 使用 `CREATE_NO_WINDOW` 标志，不创建额外窗口

**操作分类**：

| 操作 | 需要编码器 | 说明 |
|------|-----------|------|
| `memory_stats` | ❌ | 纯统计查询 |
| `memory_encoder_status` | ❌ | 查询编码器状态 |
| `memory_get_current_episode` | ❌ | 读取内存状态 |
| `memory_get_pending` | ❌ | 读取内存状态 |
| `memory_start_episode` | ❌ | 写操作（不生成向量） |
| `memory_close_episode` | ✅ | 需要生成摘要向量 |
| `memory_add_entity` | ✅ | 需要生成实体向量 |
| `memory_confirm_entity` | ✅ | 需要生成实体向量 |
| `memory_search_by_type` (无 query) | ❌ | 直接数据库按类型过滤 |
| `memory_search_by_type` (有 query) | ✅ | 语义搜索 |
| `memory_get_episode_detail` | ❌ | 按 ID 查询 |
| `memory_recall` | ✅ | 语义搜索 |
| `memory_cache_message` | ❌ | 仅保存消息 |
| `memory_list_episodes` | ❌ | 按时间排序列出（直接数据库查询） |
| `memory_clear_cache` | ❌ | 清空日志文件 |
| `memory_cleanup_messages` | ❌ | 清理旧消息 |

**设计原则**：
1. 不需要向量搜索的操作，不应依赖编码器状态
2. 按 ID/类型的查询直接走数据库，无需向量化
3. 编码器未就绪时，`memory_recall` 等语义搜索操作会返回明确错误提示

---

## 8. 文件结构

```
memory-mcp/                          # 项目根目录
├── src/
│   ├── __init__.py
│   ├── server.py                   # MCP 服务入口
│   ├── hooks/                      # Hook 脚本包（pip 安装后提供 CLI 入口点）
│   │   ├── __init__.py
│   │   ├── session_start.py        # SessionStart hook
│   │   ├── auto_save.py            # UserPromptSubmit hook
│   │   ├── save_response.py        # Stop hook
│   │   ├── session_end.py          # SessionEnd hook
│   ├── memory/
│   │   ├── __init__.py
│   │   └── manager.py              # 记忆管理器核心
│   └── vector/
│       ├── __init__.py
│       ├── store.py                # 向量存储封装
│       └── _encoder_worker.py      # 编码器工作进程脚本
├── session_start.py                # 向后兼容包装器
├── auto_save.py                    # 向后兼容包装器
├── save_response.py                # 向后兼容包装器
├── session_end.py                  # 向后兼容包装器
├── pyproject.toml
├── requirements.txt
├── README.md
├── DESIGN.md                       # 本文件
└── install.bat / install.sh        # 一键安装脚本

{project}/.claude/memory/            # 项目级
├── project_db/                     # 项目级向量数据库
├── message_cache.jsonl             # 消息缓存
├── sessions/                       # 未归档的情景
└── pending_entities.json           # 待确认实体
```

---

## 9. 实现状态

### ✅ 已完成

- [x] MCP 服务框架 (17 个工具)
- [x] 记忆管理器核心
- [x] 向量存储封装 (ChromaDB)
- [x] 4 个 Hooks 自动化
- [x] 情景自动创建/归档
- [x] 消息自动保存（去代码块）
- [x] 实体自动检测（仅用户消息）
- [x] 高置信度实体自动确认
- [x] 历史记忆检索与注入
- [x] 持久化（情景 + 实体候选）
- [x] 闲置归档（防止强制关闭时情景丢失）
- [x] **编码器加载优化**（非向量操作不阻塞）
  - [x] `memory_get_episode_detail` 移除不必要的编码器检查
  - [x] `memory_search_by_type` 无 query 时直接数据库查询
  - [x] `memory_stats` 返回编码器状态信息
  - [x] 新增 `memory_encoder_status` 工具
  - [x] warmup 过程 GIL 友好优化
- [x] **编码器进程方案升级 v3**（2026-02-08）
  - [x] 从 `ProcessPoolExecutor(spawn)` 迁移到 `subprocess.Popen` 独立工作进程
  - [x] 新增 `_encoder_worker.py` 工作进程脚本
  - [x] 解决 MCP stdio 管道继承导致子进程卡死的问题（Windows）
  - [x] JSON Lines 协议通信，稳定可靠

- [x] **日志管理功能**（2026-01-27）
  - [x] `memory_clear_cache` 清空消息缓存
  - [x] `memory_cleanup_messages` 定时清除旧消息
  - [x] `memory_list_episodes` 按时间列出所有情景（解决语义搜索遗漏问题）

- [x] **SessionStart Hook 轻量化**（2026-02-12）
  - [x] 移除 MemoryManager/chromadb 依赖，直接操作 JSON 文件
  - [x] 解决 `import chromadb` + `VectorStore.__init__` 导致 hook 超时卡死的问题
  - [x] 轻量过期情景检测（纯时间戳比较，不依赖向量操作）
  - [x] hook 耗时从 18s+ 降至 ~50ms

### 🔄 待优化

- [ ] 更智能的摘要生成（LLM 辅助）
- [ ] 实体检测规则调优
- [ ] 单元测试覆盖

---

## 10. 附录：关键设计决策

### Q: 为什么实体检测只针对用户消息？

A: 实体（Decision, Preference 等）代表**用户的决策和偏好**，不是 Claude 的建议。Claude 回复只是建议，用户确认后才是决策。

### Q: 为什么检索的是历史记忆，不是当前情景？

A: 当前情景还在进行中（active），用户已经看到了当前对话内容。检索的目的是找出**之前会话**的相关信息，帮助 Claude 了解历史上下文。

### Q: 用户偏好和项目决策冲突怎么办？

A: 不是冲突，是两个不同维度的信息。用户可能偏好 JWT，但某个项目因为特殊原因用了 Session。两者都是有用的上下文，Claude 会综合判断。

### Q: 为什么编码器未加载时，按类型查询也会卡住？

A: 这是早期设计的问题，经历了三个版本的优化：

**问题根源**：
- v1（线程方案）：后台线程加载编码器，Python GIL 导致加载时阻塞主线程
- v2（ProcessPoolExecutor）：使用 `ProcessPoolExecutor(spawn)` 在独立进程中加载，解决了 GIL 问题，但在 MCP stdio 环境下子进程卡死
- v3（subprocess.Popen）：当前方案，彻底解决

**v2 的 MCP 管道继承问题（Windows）**：
- MCP 服务器通过 stdin/stdout 与 Claude Code 通信
- `ProcessPoolExecutor(spawn)` 创建的子进程会继承父进程的管道句柄
- 子进程在 multiprocessing bootstrap 阶段尝试从继承的管道读取数据时卡死
- 从终端直接运行时没有此问题，只有在 MCP 环境下才会触发

**v3 方案（当前）**：
```python
# 使用 subprocess.Popen 显式创建新的 PIPE，不继承 MCP stdio
_worker_proc = subprocess.Popen(
    [sys.executable, worker_script, MODEL_NAME],
    stdin=subprocess.PIPE,   # 新管道，非继承
    stdout=subprocess.PIPE,  # 新管道，非继承
    stderr=subprocess.PIPE,
    creationflags=subprocess.CREATE_NO_WINDOW,  # Windows
)
```

**优化后效果**：
- 服务启动后，所有不需要编码器的操作**立即**可用（无延迟）
- 编码器在独立工作进程中加载（10-30s），完全不影响主进程
- 语义搜索在编码器就绪前会返回明确错误提示（而非卡住）
- 在 MCP stdio 环境下稳定运行（Windows/Mac/Linux）

### Q: 为什么需要 `memory_list_episodes` 工具？

A: `memory_search_by_type(entity_type="Episode")` 使用语义搜索，返回的是"与查询最相关的 top_k 条"。当用户想查看**所有**历史情景时，语义搜索会遗漏部分情景（因为相关性不够高）。

**解决方案**：新增 `memory_list_episodes` 工具，直接按时间排序查询数据库，不依赖语义搜索，确保返回**所有**情景。

**使用建议**：
- 查看"所有历史情景" → 使用 `memory_list_episodes`
- 搜索"与某话题相关的情景" → 使用 `memory_search_by_type` 或 `memory_recall`

### Q: 为什么需要日志清理功能？

A: `message_cache.jsonl` 会随着使用不断增长。虽然消息内容已做清理（去代码块、限制长度），但长期使用后文件仍可能很大。

### Q: 为什么 SessionEnd 要移除项目的 hasTrustDialogAccepted？

A: 这是一个 workaround。Claude Code 在已信任的项目目录下执行 Hooks 时可能会卡住。通过在会话结束时移除当前项目的 `hasTrustDialogAccepted`，下次启动时会重新弹出信任确认对话框，避免 Hooks 执行卡住的问题。

**实现细节**：
- 只移除 `~/.claude.json` 中 `projects[当前项目路径].hasTrustDialogAccepted` 字段
- 不影响其他项目的信任状态
- 路径格式转换：`os.getcwd()` 返回反斜杠（Windows），`.claude.json` 中使用正斜杠

**清理策略**：
1. **手动清空**：`memory_clear_cache(confirm=true)` - 适合需要完全重置的场景
2. **定时清除**：`memory_cleanup_messages(days=7)` - 保留最近 N 天的消息，适合定期维护

**建议**：可以在 Hook 中定期调用 `memory_cleanup_messages` 自动清理旧消息。


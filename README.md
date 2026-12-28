# Memory MCP Service

[![PyPI version](https://img.shields.io/pypi/v/chenxiaofie-memory-mcp)](https://pypi.org/project/chenxiaofie-memory-mcp/)
[![Python](https://img.shields.io/pypi/pyversions/chenxiaofie-memory-mcp)](https://pypi.org/project/chenxiaofie-memory-mcp/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

<!-- mcp-name: io.github.chenxiaofie/memory-mcp -->

[English](README.md) | [中文](README_zh.md)

A persistent memory MCP service for Claude Code. Automatically saves conversations and retrieves relevant history across sessions.

**What it does:** Every time you chat with Claude Code, your conversation context (decisions, preferences, key discussions) is saved and automatically recalled in future sessions — so Claude always has the background it needs.
![Memory recall demo - retrieving past session history](image.png)
## Quick Start

### Prerequisites

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) (Python package runner):

```bash
# Windows
powershell -c "irm https://astral.sh/uv/install.ps1 | iex"

# Mac/Linux
curl -LsSf https://astral.sh/uv/install.sh | sh
```

> Requires Python 3.10 - 3.13 (chromadb is not compatible with Python 3.14+).

### 1. Initialize (First Time Only)

Download the vector model (~480MB, one-time):

```bash
uvx --from chenxiaofie-memory-mcp memory-mcp-init
```

### 2. Add MCP Server to Claude Code

```bash
claude mcp add memory-mcp -s user -- uvx --from chenxiaofie-memory-mcp memory-mcp
```

### 3. Configure Hooks (Recommended)

Hooks enable **fully automatic** message saving. Without hooks, you need to manually call memory tools.

Add the following to `~/.claude/settings.json`:

```json
{
  "hooks": {
    "SessionStart": [{
      "matcher": ".*",
      "hooks": [{ "type": "command", "command": "uvx --from chenxiaofie-memory-mcp memory-mcp-session-start" }]
    }],
    "UserPromptSubmit": [{
      "matcher": ".*",
      "hooks": [{ "type": "command", "command": "uvx --from chenxiaofie-memory-mcp memory-mcp-auto-save" }]
    }],
    "Stop": [{
      "matcher": ".*",
      "hooks": [{ "type": "command", "command": "uvx --from chenxiaofie-memory-mcp memory-mcp-save-response" }]
    }],
    "SessionEnd": [{
      "matcher": ".*",
      "hooks": [{ "type": "command", "command": "uvx --from chenxiaofie-memory-mcp memory-mcp-session-end" }]
    }]
  }
}
```

### 4. Verify

```bash
claude mcp list
```

You should see `memory-mcp: ... - ✓ Connected`.

That's it! Start a new Claude Code session and your conversations will be automatically saved and recalled.

## How It Works

```
User Message  ──► Save (hook, file append only)
Claude Reply  ──► Save (hook, file append only)
Session End / 1h idle ──► MCP server archives the episode ──► LLM writes a summary (optional)
Next prompt   ──► hook asks the MCP server ──► related memories attached for Claude
```

- **Episodes**: Each conversation session is an "episode"; replying after more than an hour starts a new one linked to the previous
- **Entities**: Key knowledge extracted from conversations (decisions, preferences, concepts)
- **Dual-layer storage**: User-level (shared across projects) + Project-level (isolated per project)
- **Semantic search**: Vector-based retrieval finds relevant past context

### Automatic recall

On each prompt, the hook asks the running server for related memories and attaches them for Claude (local only; skipped if the server is not ready or takes over 1.5 seconds). Weak matches are left out, and nothing is offered twice in the same episode. Only individual entities and episodes with a written summary are offered, so **enabling summaries below is recommended**; otherwise very little is recalled automatically.

### Summaries (optional, off by default)

after an episode is archived, an LLM can write a summary and split decisions and preferences into separate entities; new conclusions deprecate the ones they overturn. When enabled, each conversation is sent to the service you choose and uses its quota. When disabled, only a list of topics is kept. Set these environment variables on the MCP server:

| Variable | Description |
|---|---|
| `MEMORY_MCP_SUMMARY` | `off` (default), `claude` (local `claude` command, existing account), or `openai` (any OpenAI-compatible service, such as DeepSeek, Qwen, Kimi, or local Ollama) |
| `MEMORY_MCP_SUMMARY_MODEL` | Model name. Defaults to `sonnet` for `claude`; required for `openai` |
| `MEMORY_MCP_SUMMARY_BASE_URL` | `openai` only, e.g. `http://localhost:11434/v1` |
| `MEMORY_MCP_SUMMARY_API_KEY` | `openai` only; optional for local services |

```bash
claude mcp add memory-mcp -s user -e MEMORY_MCP_SUMMARY=claude -- uvx --from chenxiaofie-memory-mcp memory-mcp
```

## Usage

### Automatic Mode (With Hooks)

Once hooks are configured, everything is automatic. Claude will see relevant history from past sessions as context.

### Manual Mode

You can also call memory tools directly in Claude Code:

```
# Start a new episode
memory_start_episode("Login Feature Development", ["auth"])

# Record a decision
memory_add_entity("Decision", "Use JWT + Redis", "For distributed deployment")

# Search history
memory_recall("login implementation")

# Close episode
memory_close_episode("Completed JWT login feature")
```

## Hooks Reference

| Hook | What it does | Timing |
|------|-------------|--------|
| SessionStart | Does nothing; kept for existing configs (episodes start with the first message) | ~0.3s |
| UserPromptSubmit | Saves user message + attaches related memories | ~0.4s, waits 1.5s at most |
| Stop | Saves assistant response | ~0.3s |
| SessionEnd | Marks the episode as ended; also removes the project's trust flag, so Claude Code asks again next time | ~0.3s |

## Tools Reference

| Tool | Description |
|------|-------------|
| `memory_start_episode` | Start a new episode |
| `memory_close_episode` | Close and archive current episode |
| `memory_get_current_episode` | Get current active episode |
| `memory_add_entity` | Add a knowledge entity |
| `memory_confirm_entity` | Confirm a detected entity candidate |
| `memory_reject_candidate` | Reject a false detection |
| `memory_deprecate_entity` | Mark an entity as outdated |
| `memory_get_pending` | List pending entity candidates |
| `memory_recall` | Semantic search across episodes and entities |
| `memory_search_by_type` | Search entities by type |
| `memory_get_episode_detail` | Get full episode details |
| `memory_list_episodes` | List all episodes chronologically |
| `memory_stats` | Get system statistics |
| `memory_encoder_status` | Check vector encoder status |
| `memory_cache_message` | Manually cache a message |
| `memory_clear_cache` | Clear message cache |
| `memory_cleanup_messages` | Clean up old cached messages |

## Entity Types

| Type | Level | Description |
|------|-------|-------------|
| `Decision` | Project | Technical decisions for this project |
| `Architecture` | Project | Architecture designs |
| `File` | Project | Important file descriptions |
| `Preference` | User | Personal preferences (shared across projects) |
| `Concept` | User | General concepts |
| `Habit` | User | Work habits |

## Storage Locations

- **User-level**: `~/.claude-memory/` (`%APPDATA%\claude-memory` on Windows)
- **Project-level**: `{project-root}/.claude/memory/`

The project-level folder holds full conversation text; consider adding it to `.gitignore`.

<details>
<summary>Alternative: Install from source</summary>

If you need to run from source (e.g., for development):

```bash
git clone https://github.com/chenxiaofie/memory-mcp.git
cd memory-mcp
# Windows:
install.bat
# Mac/Linux:
chmod +x install.sh && ./install.sh
```

Then configure MCP server with the venv Python:

```bash
# Windows:
claude mcp add memory-mcp -s user -- "C:\path\to\memory-mcp\venv310\Scripts\python.exe" -m memory_mcp.server

# Mac/Linux:
claude mcp add memory-mcp -s user -- /path/to/memory-mcp/venv310/bin/python -m memory_mcp.server
```

</details>

## Author

**陈佳俊 (Jiajun Chen)** — front-end engineer based in Hangzhou, China.
GitHub [@chenxiaofie](https://github.com/chenxiaofie) · feifeichen1999@gmail.com

本项目由**陈佳俊**（GitHub: [chenxiaofie](https://github.com/chenxiaofie)）开发并维护。

## License

MIT License - see [LICENSE](LICENSE) file for details.

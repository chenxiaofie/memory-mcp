"""
会话记录（纯文件，不依赖 ChromaDB / 向量模型）

hook 每次都是新进程，必须快，所以只在这里追加文件；
归档进向量库由常驻的 MCP 服务完成（见 MemoryManager.archive_finished）。

布局（<project>/.claude/memory/ 下）：
  message_cache.jsonl      所有消息，每行一条，带 session_id 和 episode_id
  sessions/<情景id>.json   未归档的情景，文件修改时间 = 最后活动时间

每个 Claude 会话各有自己的情景，同一项目开多个窗口互不影响。
情景在会话结束、或闲置超过 IDLE_SECONDS 后可归档；之后再说话会开新情景。
"""

import functools
import json
import os
import random
import re
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional
from uuid import uuid4

IDLE_SECONDS = 60 * 60
# 归档进程中途退出时，超过这个时间的占用视为失效
CLAIM_TIMEOUT_SECONDS = 10 * 60
MAX_CONTENT_LENGTH = 8000
LOCK_TIMEOUT_SECONDS = 15  # 要小于 Claude Code 的 hook 超时（30 秒）

if os.name == "nt":
    import msvcrt

    def _try_lock(f):
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(f):
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _try_lock(f):
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(f):
        fcntl.flock(f, fcntl.LOCK_UN)


def resolve_project_path(hook_input: Optional[Dict] = None) -> str:
    """项目根目录。会话中途 cd 会改变 cwd，所以优先用 CLAUDE_PROJECT_DIR"""
    return (
        os.environ.get("CLAUDE_PROJECT_DIR")
        or os.getcwd()
        or (hook_input or {}).get("cwd", "")
    )


def clean_content(content: str) -> str:
    """去掉代码块并限制长度，行内代码保留（常是关键名词）"""
    cleaned = re.sub(r'```[^\n]*\n[\s\S]*?```', '[代码块已省略]', content).strip()
    if len(cleaned) > MAX_CONTENT_LENGTH:
        cleaned = cleaned[:MAX_CONTENT_LENGTH] + "...[已截断]"
    return cleaned


def locked(method):
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.lock():
            return method(self, *args, **kwargs)
    return wrapper


class SessionStore:
    def __init__(self, project_path: str):
        self.project_name = os.path.basename(os.path.normpath(project_path))
        self.memory_dir = Path(project_path) / ".claude" / "memory"
        self.sessions_dir = self.memory_dir / "sessions"
        self.cache_file = self.memory_dir / "message_cache.jsonl"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self._thread_lock = threading.RLock()
        self._lock_depth = 0

    @contextmanager
    def lock(self):
        """
        跨进程锁。Windows 的追加写不是原子的，多个窗口同时写会互相覆盖；
        正在被读取的文件也不能被替换。进程退出时系统会自动释放。
        """
        with self._thread_lock:
            if self._lock_depth:
                self._lock_depth += 1
                try:
                    yield
                finally:
                    self._lock_depth -= 1
                return

            with open(self.sessions_dir / ".lock", "a+b") as f:
                deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
                while True:
                    try:
                        _try_lock(f)
                        break
                    except OSError:
                        if time.monotonic() > deadline:
                            raise TimeoutError("记忆文件被其他进程占用")
                        time.sleep(random.uniform(0.001, 0.02))
                self._lock_depth = 1
                try:
                    yield
                finally:
                    self._lock_depth = 0
                    _unlock(f)

    @contextmanager
    def try_exclusive(self, name: str):
        """抢占一件耗时的后台工作，抢不到得到 False。与 lock() 无关，不会挡住存消息"""
        with open(self.sessions_dir / f".{name}.lock", "a+b") as f:
            try:
                _try_lock(f)
            except OSError:
                yield False
                return
            try:
                yield True
            finally:
                _unlock(f)

    # ---------- 读写单个情景文件 ----------

    def _path(self, episode_id: str) -> Path:
        return self.sessions_dir / f"{episode_id}.json"

    def _write(self, record: Dict):
        """先写临时文件再替换，读的一方不会看到半个文件"""
        path = self._path(record["episode"]["id"])
        tmp = path.with_suffix(f".tmp-{uuid4().hex[:8]}")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, indent=2))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)

    @locked
    def _records(self) -> List[Dict]:
        """所有未归档情景，最近活动的在前"""
        found = []
        for path in self.sessions_dir.glob("ep_*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                record["last_activity"] = path.stat().st_mtime
                found.append(record)
            except (OSError, ValueError):
                continue  # 刚被别的进程归档，或文件损坏
        return sorted(found, key=lambda r: r["last_activity"], reverse=True)

    def unarchived(self) -> List[Dict]:
        """还没归档的情景，最近活动的在前"""
        return self._records()

    @staticmethod
    def _finished(record: Dict) -> bool:
        return bool(record.get("ended_at")) or time.time() - record["last_activity"] >= IDLE_SECONDS

    # ---------- 会话 ----------

    def current(self, session_id: Optional[str] = None) -> Optional[Dict]:
        """该会话进行中的情景；不给 session_id 时取最近活动的一个"""
        for record in self._records():
            if self._finished(record):
                continue
            if session_id is None or record["session_id"] == session_id:
                return record
        return None

    @locked
    def start(self, session_id: str, title: Optional[str] = None, tags: Optional[List[str]] = None) -> Dict:
        """为会话开一个新情景，原来进行中的那个标记为结束"""
        self.end(session_id, "superseded")
        now = datetime.now()
        record = {
            "session_id": session_id,
            "episode": {
                "id": f"ep_{uuid4().hex[:8]}",
                "title": title or f"{self.project_name} 开发会话 {now.strftime('%m-%d %H:%M')}",
                "tags": tags if tags is not None else ["auto", "session", self.project_name],
                "status": "active",
                "created_at": now.isoformat(),
                "entity_ids": [],
            },
        }
        self._write(record)
        return record

    def append(self, session_id: str, role: str, content: str) -> Dict:
        """追加一条消息，需要时自动开情景。返回时已落盘，蓝屏或断电也不会丢"""
        with open(self.cache_file, "a+b") as f:
            with self.lock():
                record = self.current(session_id) or self.start(session_id)
                previous = self._last_message(f, record["episode"]["id"])
                if previous and (previous["role"], previous["content"]) == (role, clean_content(content)):
                    return previous  # 打断后原样重发，不重复记
                message = {
                    "id": f"msg_{uuid4().hex[:8]}",
                    "role": role,
                    "content": clean_content(content),
                    "timestamp": datetime.now().isoformat(),
                    "session_id": session_id,
                    "episode_id": record["episode"]["id"],
                }
                if f.seek(0, os.SEEK_END) > 0:
                    f.seek(-1, os.SEEK_END)
                    if f.read(1) != b"\n":
                        f.write(b"\n")  # 上次写到一半就断了，另起一行，别连累这一条
                f.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
                f.flush()
                os.utime(self._path(record["episode"]["id"]))
            os.fsync(f.fileno())  # 放在锁外，落盘慢时不耽误其他窗口
        return message

    @staticmethod
    def _last_message(f, episode_id: str) -> Optional[Dict]:
        """该情景的上一条消息，只看文件末尾一小段"""
        size = f.seek(0, os.SEEK_END)
        f.seek(max(0, size - 128 * 1024))
        for line in reversed(f.read().split(b"\n")):
            if episode_id.encode() not in line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if message.get("episode_id") == episode_id:
                return message
        return None

    def recalled(self, episode_id: str) -> List[str]:
        """这一段对话里已经递给过 Claude 的记忆"""
        return self._read(episode_id).get("recalled", [])

    @locked
    def mark_recalled(self, episode_id: str, memory_ids: List[str]):
        record = self._read(episode_id)
        if record:
            record["recalled"] = record.get("recalled", []) + memory_ids
            self._write(record)

    def _read(self, episode_id: str) -> Dict:
        with self.lock():
            try:
                return json.loads(self._path(episode_id).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return {}

    @locked
    def end(self, session_id: str, reason: str = "session_end"):
        for record in self._records():
            if record["session_id"] == session_id and not record.get("ended_at"):
                self._mark_ended(record, reason)

    def _mark_ended(self, record: Dict, reason: str):
        record = {k: v for k, v in record.items() if k != "last_activity"}
        record["ended_at"] = datetime.now().isoformat()
        record["end_reason"] = reason
        self._write(record)

    @locked
    def link_entity(self, episode_id: str, entity_id: str):
        path = self._path(episode_id)
        try:
            mtime = path.stat().st_mtime
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        record["episode"]["entity_ids"].append(entity_id)
        self._write(record)
        os.utime(path, (mtime, mtime))

    def messages(self, episode_id: str) -> List[Dict]:
        if not self.cache_file.exists():
            return []
        found = []
        with open(self.cache_file, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if episode_id not in line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                if message.get("episode_id") == episode_id:
                    found.append(message)
        return found

    # ---------- 归档（只由 MCP 服务调用） ----------

    @locked
    def finished(self) -> List[Dict]:
        self._recover_claims()
        return [r for r in self._records() if self._finished(r)]

    @locked
    def claim(self, episode_id: str) -> Optional[Path]:
        """占用一个情景。改名是原子的，多个服务同时归档时只有一个成功"""
        path = self._path(episode_id)
        claimed = path.with_suffix(".claimed")
        try:
            os.rename(path, claimed)
            os.utime(claimed)
            return claimed
        except OSError:
            return None

    @locked
    def release(self, claimed: Path):
        """归档失败，放回去等下次"""
        os.replace(claimed, claimed.with_suffix(".json"))

    def _recover_claims(self):
        for claimed in self.sessions_dir.glob("ep_*.claimed"):
            try:
                if time.time() - claimed.stat().st_mtime < CLAIM_TIMEOUT_SECONDS:
                    continue
                self.release(claimed)
                record = json.loads(claimed.with_suffix(".json").read_text(encoding="utf-8"))
                if not record.get("ended_at"):
                    self._mark_ended(record, "recovered")
            except (OSError, ValueError):
                continue

"""
记忆管理器
实现情景+实体记忆模式，支持项目级和用户级存储
"""

import os
import re
import json
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Optional, Any, Tuple
from uuid import uuid4
from ..sessions import SessionStore, locked
from ..vector import VectorStore, is_encoder_ready
from .. import recent
from . import relevance, summarizer


class MemoryManager:
    """
    情景+实体记忆管理器

    - 用户级: 存储 Preference, Concept, Habit
    - 项目级: 存储 Decision, Episode, File, Architecture
    """

    # 实体类型分类
    USER_LEVEL_TYPES = {"Preference", "Concept", "Habit"}
    PROJECT_LEVEL_TYPES = {"Decision", "Episode", "File", "Architecture"}

    # 实体检测规则（模式 + 关键词 + 置信度）
    DETECTION_RULES = {
        "Decision": {
            "patterns": [
                r"(?:我|我们)?(?:决定|确定|选择|采用|使用)(?:了)?(.{5,50}?)(?:方案|方式|方法|来|作为|进行)?",
                r"(?:最终|最后)?(?:选择|采用|决定)(?:了)?(.{5,50})",
                r"(.{5,30}?)(?:是|作为)(?:最佳|最好|更好的)?(?:选择|方案)",
            ],
            "keywords": ["决定", "采用", "选择", "确定使用", "决策", "敲定"],
            "min_confidence": 0.7,
        },
        "Architecture": {
            "patterns": [
                r"(?:采用|使用|基于)(.{5,50}?)(?:架构|设计|模式|结构)",
                r"(?:架构|设计|结构)(?:是|为|采用)(.{5,50})",
                r"(.{5,30}?)(?:分层|模块化|微服务|单体)",
            ],
            "keywords": ["架构", "设计模式", "分层", "模块", "组件结构"],
            "min_confidence": 0.7,
        },
        "Preference": {
            "patterns": [
                r"(?:我|用户)?(?:喜欢|偏好|倾向于|更愿意)(.{5,50})",
                r"(?:prefer|偏好)(?:使用|用)?(.{5,50})",
            ],
            "keywords": ["喜欢", "偏好", "倾向于", "prefer", "更喜欢"],
            "min_confidence": 0.6,
        },
        "Concept": {
            "patterns": [
                r"(.{2,20}?)(?:是指|是什么|的意思是|定义为)(.{10,100})",
                r"(?:什么是|解释一下)(.{2,20})",
                r"我是(.{2,20}?)(?:，|,|。|$)",  # 用户身份：我是XXX
                r"我叫(.{2,10})",  # 用户身份：我叫XXX
                r"我的名字是(.{2,10})",  # 用户身份：我的名字是XXX
                r"(?:我|用户)是(.{2,30}?)(?:的|，|,|。|$)",  # 用户角色/身份
            ],
            "keywords": ["是什么", "什么是", "意思是", "定义", "概念", "解释", "我是", "我叫"],
            "min_confidence": 0.5,
        },
        "Habit": {
            "patterns": [
                r"(?:我|用户)?(?:习惯|总是|一般会|通常|每次都)(.{5,50})",
            ],
            "keywords": ["习惯", "总是", "一般会", "通常", "每次都"],
            "min_confidence": 0.6,
        },
        "File": {
            "patterns": [
                r"(.{5,50}\.(?:ts|js|vue|py|java|go))(?:文件)?(?:负责|处理|实现|包含)(.{5,50})",
                r"(?:在|修改|创建|查看)(.{5,50}\.(?:ts|js|vue|py|java|go))",
            ],
            "keywords": [".ts", ".js", ".vue", ".py", "文件负责", "文件处理"],
            "min_confidence": 0.8,
        },
    }

    # 自动确认的置信度阈值
    AUTO_CONFIRM_THRESHOLD = 0.85

    # 总结失败几次后放弃（话题列表仍在）
    MAX_SUMMARY_ATTEMPTS = 5
    # 写总结时给模型看多少条已有结论，用来去重和更新
    KNOWN_CONCLUSIONS_LIMIT = 200

    def __init__(
        self,
        project_path: Optional[str] = None,
        user_path: Optional[str] = None
    ):
        # 用户级路径（全局）
        self.user_path = Path(user_path or self._get_default_user_path())
        self.user_path.mkdir(parents=True, exist_ok=True)

        # 项目级路径
        self.sessions = SessionStore(str(project_path or os.getcwd()))
        self.project_path = self.sessions.memory_dir
        # 恢复旧对话时这个值可能对不上，_current_record 会退回到最近活动的情景
        self.session_id = os.environ.get("CLAUDE_CODE_SESSION_ID")

        # 初始化向量存储
        self.user_store = VectorStore(
            str(self.user_path / "user_db"),
            collection_name="user_memory"
        )
        self.project_store = VectorStore(
            str(self.project_path / "project_db"),
            collection_name="project_memory"
        )

        # 消息缓存文件
        self.cache_file = self.sessions.cache_file

        # 待确认实体文件
        self.pending_file = self.project_path / "pending_entities.json"

        # 待确认的实体候选
        self.pending_entities: List[Dict] = []

        # 加载状态
        self._load_pending_entities()

    def _get_default_user_path(self) -> str:
        """获取默认用户目录"""
        if os.name == 'nt':  # Windows
            return os.path.join(os.environ.get('APPDATA', ''), 'claude-memory')
        else:  # Mac/Linux
            return os.path.expanduser('~/.claude-memory')

    def _current_record(self) -> Optional[Dict]:
        """每次从磁盘读，因为消息由 hook 进程写入"""
        if self.session_id:
            record = self.sessions.current(self.session_id)
            if record:
                return record
        return self.sessions.current()

    @property
    def current_episode(self) -> Optional[Dict]:
        record = self._current_record()
        return record["episode"] if record else None

    @property
    def current_messages(self) -> List[Dict]:
        episode = self.current_episode
        return self.sessions.messages(episode["id"]) if episode else []

    def _load_pending_entities(self):
        """加载待确认的实体"""
        if self.pending_file.exists():
            try:
                with open(self.pending_file, 'r', encoding='utf-8') as f:
                    self.pending_entities = json.load(f)
            except (json.JSONDecodeError, IOError):
                self.pending_entities = []

    def _save_pending_entities(self):
        """保存待确认的实体"""
        with open(self.pending_file, 'w', encoding='utf-8') as f:
            json.dump(self.pending_entities, f, ensure_ascii=False, indent=2)

    # ==================== 消息缓存 ====================

    def cache_message(self, role: str, content: str) -> Dict:
        """缓存消息（实时存储，防丢失）"""
        record = self._current_record()
        session_id = record["session_id"] if record else (self.session_id or "manual")
        message = self.sessions.append(session_id, role, content)

        # 只对用户消息检测实体（用户的决策/偏好，不是 Claude 的建议）
        if role == "user":
            self._detect_and_process_entities(content)

        return message

    def _detect_and_process_entities(self, content: str):
        """检测实体并处理（自动确认高置信度的）"""
        candidates = self._detect_candidates(content)

        for candidate in candidates:
            if candidate["confidence"] >= self.AUTO_CONFIRM_THRESHOLD:
                # 高置信度，自动确认
                self.add_entity(
                    entity_type=candidate["type"],
                    content=candidate["extracted_content"],
                    reason=f"自动确认 (置信度: {candidate['confidence']:.2f})"
                )
            else:
                # 低置信度，加入待确认列表
                self.pending_entities.append(candidate)

        # 保存待确认列表
        self._save_pending_entities()

    def _detect_candidates(self, content: str) -> List[Dict]:
        """检测可能的实体候选"""
        candidates = []
        detected_contents = set()  # 避免重复

        for entity_type, rules in self.DETECTION_RULES.items():
            # 先用正则模式匹配，提取关键内容
            for pattern in rules.get("patterns", []):
                try:
                    matches = re.findall(pattern, content, re.IGNORECASE)
                    for match in matches:
                        # match 可能是 tuple（多个捕获组）或 str
                        if isinstance(match, tuple):
                            extracted = " ".join(m for m in match if m).strip()
                        else:
                            extracted = match.strip()

                        if extracted and len(extracted) > 3 and extracted not in detected_contents:
                            detected_contents.add(extracted)
                            candidates.append({
                                "id": f"cand_{uuid4().hex[:8]}",
                                "type": entity_type,
                                "extracted_content": extracted[:200],  # 限制长度
                                "source_snippet": content[:300],  # 原文片段
                                "confidence": rules.get("min_confidence", 0.5) + 0.2,  # 模式匹配加分
                                "status": "pending",
                                "detected_at": datetime.now().isoformat(),
                                "detection_method": "pattern"
                            })
                except re.error:
                    continue

            # 再用关键词匹配（置信度较低）
            keywords = rules.get("keywords", [])
            if any(kw in content for kw in keywords):
                # 检查是否已有更高置信度的候选
                existing_types = {c["type"] for c in candidates}
                if entity_type not in existing_types:
                    # 提取包含关键词的句子
                    sentences = re.split(r'[。！？\n]', content)
                    for sentence in sentences:
                        if any(kw in sentence for kw in keywords) and len(sentence) > 5:
                            if sentence not in detected_contents:
                                detected_contents.add(sentence)
                                candidates.append({
                                    "id": f"cand_{uuid4().hex[:8]}",
                                    "type": entity_type,
                                    "extracted_content": sentence[:200],
                                    "source_snippet": content[:300],
                                    "confidence": rules.get("min_confidence", 0.5),
                                    "status": "pending",
                                    "detected_at": datetime.now().isoformat(),
                                    "detection_method": "keyword"
                                })
                            break  # 每种类型只取一个关键词匹配

        return candidates

    # ==================== 情景管理 ====================

    def start_episode(self, title: str, tags: List[str] = None) -> Dict:
        """开始新情景，当前情景标记为结束，稍后归档"""
        record = self._current_record()
        session_id = record["session_id"] if record else (self.session_id or "manual")
        return self.sessions.start(session_id, title, tags or [])["episode"]

    def close_episode(self, summary: Optional[str] = None) -> Optional[Dict]:
        """关闭当前情景并立即归档"""
        record = self._current_record()
        return self._archive(record, summary) if record else None

    def archive_finished(self) -> int:
        """把已结束或闲置的情景归档进向量库，返回归档数量"""
        return sum(1 for record in self.sessions.finished() if self._archive(record))

    def save_recent(self):
        """更新新对话开场要带的内容"""
        recent.save(self.sessions.memory_dir, self.list_all_episodes(limit=None))

    def _archive(self, record: Dict, summary: Optional[str] = None) -> Optional[Dict]:
        episode = record["episode"]
        claimed = self.sessions.claim(episode["id"])
        if not claimed:
            return None  # 别的服务正在归档

        try:
            messages = self.sessions.messages(episode["id"])
            if messages or summary:
                # 先存话题列表，马上就能搜到；大模型的总结由 summarize_pending 随后补上
                has_dialogue = {"user", "assistant"} <= {m["role"] for m in messages}
                wanted = summarizer.PROVIDER != "off" and has_dialogue and not summary
                summary_status = "pending" if wanted else "none"
                summary = summary or self._generate_summary(episode, messages)
                self.project_store.upsert(
                    doc_id=episode["id"],
                    content=summary,
                    metadata={
                        "title": episode["title"],
                        "tags": ",".join(episode["tags"]),
                        "status": "completed",
                        "entity_ids": ",".join(episode["entity_ids"]),
                        "type": "Episode",
                        "message_count": len(messages),
                        "created_at": episode["created_at"],
                        "closed_at": datetime.now().isoformat(),
                        # 一场对话隔得久会分成几段，靠它找到同场的其他段
                        "session_id": record["session_id"],
                        "summary_status": summary_status,
                        "summary_attempts": 0,
                    },
                )
        except Exception:
            self.sessions.release(claimed)
            raise

        claimed.unlink()
        return {**episode, "status": "completed", "summary": summary}

    # ==================== 总结 ====================

    def summarize_pending(self) -> int:
        """
        给已归档、还没总结的情景补上大模型写的总结，返回完成数量。
        失败会抛异常并记一次，由调用方隔一段时间再试
        """
        if not summarizer.is_enabled():
            return 0
        # 开多个窗口就有多个服务，同一时间只让一个来写
        with self.sessions.try_exclusive("summarize") as acquired:
            if not acquired:
                return 0
            pending = [
                e for e in self.list_all_episodes(order="asc", limit=None)
                if e["metadata"].get("summary_status") == "pending"
            ]
            for episode in pending:
                self._summarize(episode)
            return len(pending)

    def _summarize(self, episode: Dict):
        episode_id, metadata = episode["id"], episode["metadata"]
        try:
            messages = self.sessions.messages(episode_id)
            if not messages:  # 原始消息已被清理，没有可总结的
                self.project_store.update(episode_id, metadata={"summary_status": "none"})
                return
            known = self._known_conclusions()
            result = summarizer.summarize(messages, known, self._previous_summary(episode))
            self._save_summary(episode, result, {k["id"] for k in known})
        except Exception:
            attempts = metadata.get("summary_attempts", 0) + 1
            status = "failed" if attempts >= self.MAX_SUMMARY_ATTEMPTS else "pending"
            self.project_store.update(
                episode_id, metadata={"summary_attempts": attempts, "summary_status": status}
            )
            raise

    def _known_conclusions(self) -> List[Dict]:
        found = [
            e
            for store, types in (
                (self.project_store, self.PROJECT_LEVEL_TYPES - {"Episode"}),
                (self.user_store, self.USER_LEVEL_TYPES),
            )
            for entity_type in types
            for e in store.get_by_type(entity_type, limit=None)
        ]
        found.sort(key=lambda e: e["metadata"].get("created_at", ""))
        return found[-self.KNOWN_CONCLUSIONS_LIMIT:]

    def _previous_summary(self, episode: Dict) -> Optional[str]:
        """同一场对话的上一段"""
        metadata = episode["metadata"]
        earlier = [
            e for e in self.list_all_episodes(order="desc", limit=None)
            if e["metadata"].get("session_id") == metadata.get("session_id")
            and e["metadata"]["created_at"] < metadata["created_at"]
        ]
        return earlier[0]["content"] if metadata.get("session_id") and earlier else None

    def _save_summary(self, episode: Dict, result: Dict, known_ids: set):
        episode_id, metadata = episode["id"], episode["metadata"]
        entity_ids = [i for i in metadata.get("entity_ids", "").split(",") if i]

        # 每条结论单独存一份，搜得到具体的事，也能单独作废
        for entity_type, store, items in (
            ("Decision", self.project_store, result["decisions"]),
            ("Preference", self.user_store, result["preferences"]),
        ):
            for i, item in enumerate(items):
                # 编号固定，中途断了重来时覆盖，不会存两遍
                entity_id = f"ent_{episode_id}_{entity_type.lower()}_{i}"
                store.upsert(entity_id, item["text"], {
                    "type": entity_type,
                    "status": "active",
                    "reason": "对话总结",
                    "related_ids": "",
                    "episode_id": episode_id,
                    "created_at": metadata["created_at"],
                })
                if entity_id not in entity_ids:
                    entity_ids.append(entity_id)
                for old_id in item["replaces"]:
                    if old_id in known_ids and old_id != entity_id:  # 模型可能编出不存在的编号
                        self.deprecate_entity(old_id, superseded_by=entity_id)

        lines = [result["title"], result["summary"]]
        if result["open_items"]:
            lines += ["没做完的：", *(f"- {t}" for t in result["open_items"])]
        self.project_store.upsert(episode_id, "\n".join(lines), {
            **metadata,
            "title": result["title"],
            "entity_ids": ",".join(entity_ids),
            "summary_status": "done",
        })

    @staticmethod
    def _generate_summary(episode: Dict, messages: List[Dict]) -> str:
        """列出用户说过的话作为话题"""
        topics = [
            m["content"].strip().split("\n")[0][:80]
            for m in messages
            if m["role"] == "user" and m["content"].strip()
        ]
        lines = [episode["title"], *(f"- {t}" for t in topics[:20])]
        if len(topics) > 20:
            lines.append(f"- ... 等 {len(topics) - 20} 条更多")
        return "\n".join(lines)

    def get_current_episode(self) -> Optional[Dict]:
        """获取当前情景"""
        return self.current_episode

    # ==================== 实体管理 ====================

    def add_entity(
        self,
        entity_type: str,
        content: str,
        reason: Optional[str] = None,
        related_ids: List[str] = None
    ) -> Dict:
        """添加实体"""
        entity_id = f"ent_{uuid4().hex[:8]}"
        episode = self.current_episode

        metadata = {
            "type": entity_type,
            "status": "active",
            "reason": reason or "",
            "related_ids": ",".join(related_ids or []),
            "episode_id": episode["id"] if episode else "",
            "created_at": datetime.now().isoformat()
        }

        # 根据类型选择存储位置
        if entity_type in self.USER_LEVEL_TYPES:
            self.user_store.add(entity_id, content, metadata)
        else:
            self.project_store.add(entity_id, content, metadata)

        # 关联到当前情景
        if episode:
            self.sessions.link_entity(episode["id"], entity_id)

        return {
            "id": entity_id,
            "type": entity_type,
            "content": content,
            "metadata": metadata
        }

    def confirm_entity(self, candidate_id: str, entity_type: str, content: str) -> Dict:
        """确认候选实体"""
        # 移除候选
        self.pending_entities = [
            p for p in self.pending_entities if p["id"] != candidate_id
        ]
        self._save_pending_entities()

        # 添加正式实体
        return self.add_entity(entity_type, content)

    def reject_candidate(self, candidate_id: str):
        """拒绝候选实体"""
        self.pending_entities = [
            p for p in self.pending_entities if p["id"] != candidate_id
        ]
        self._save_pending_entities()

    def clear_old_pending(self, days: int = 7):
        """清理超过指定天数的待确认实体"""
        cutoff = datetime.now().timestamp() - (days * 24 * 3600)
        self.pending_entities = [
            p for p in self.pending_entities
            if datetime.fromisoformat(p["detected_at"]).timestamp() > cutoff
        ]
        self._save_pending_entities()

    def deprecate_entity(self, entity_id: str, superseded_by: Optional[str] = None):
        """废弃实体"""
        # 尝试在两个存储中查找
        entity = self.project_store.get(entity_id)
        store = self.project_store

        if not entity:
            entity = self.user_store.get(entity_id)
            store = self.user_store

        if entity:
            metadata = entity["metadata"]
            metadata["status"] = "deprecated"
            metadata["deprecated_at"] = datetime.now().isoformat()
            if superseded_by:
                metadata["superseded_by"] = superseded_by

            store.update(entity_id, metadata=metadata)

    def get_pending_entities(self) -> List[Dict]:
        """获取待确认的实体"""
        return self.pending_entities

    # ==================== 检索 ====================

    def recall(
        self,
        query: str,
        top_k: int = 5,
        include_deprecated: bool = False
    ) -> Dict:
        """综合检索"""
        # 记录搜索模式（向量搜索 or 关键词降级）
        using_vector_search = is_encoder_ready()

        # 实体过滤条件：active 或包含 deprecated
        entity_filter = None if include_deprecated else {"status": "active"}

        # Episode 过滤条件：completed（已归档的情景）
        episode_filter = {"$and": [{"type": "Episode"}, {"status": "completed"}]}

        # 检索项目级实体（排除 Episode）
        entity_filter_with_type = {"$and": [{"type": {"$ne": "Episode"}}, {"status": "active"}]} if not include_deprecated else {"type": {"$ne": "Episode"}}
        project_entities = self.project_store.search(
            query,
            top_k=top_k,
            where=entity_filter_with_type
        )

        # 单独检索 Episode（使用 completed 状态）
        episodes = self.project_store.search(
            query,
            top_k=top_k,
            where=episode_filter
        )

        # 检索用户级
        user_results = self.user_store.search(
            query,
            top_k=top_k,
            where=entity_filter
        )

        # 合并实体结果
        entities = project_entities + user_results

        result = {
            "episodes": episodes,
            "entities": entities,
            "current": {
                "episode": self.current_episode,
                "recent_messages": self.current_messages[-5:]
            }
        }

        # 如果使用了降级搜索，添加提示
        if not using_vector_search:
            result["_note"] = "向量编码器正在初始化中，当前使用关键词匹配（结果可能不够精确）"

        return result

    def recall_related(self, query: str, exclude: List[str]) -> List[Dict]:
        """
        主动带出相关记忆，没有够相关的就返回空列表。
        只用单条结论和大模型写过总结的情景；只有话题列表的旧情景没有信息量
        """
        entities = {"$and": [{"type": {"$ne": "Episode"}}, {"status": "active"}]}
        episodes = {"$and": [{"type": "Episode"}, {"summary_status": "done"}]}
        candidates, documents = [], []
        for store, where in (
            (self.project_store, entities),
            (self.project_store, episodes),
            (self.user_store, entities),
        ):
            stored = store.collection.get(where=where, include=["documents"])["documents"]
            if not stored:
                continue
            documents += stored
            # 多取一些，排除已递过的之后仍有得选
            top_k = min(len(stored), relevance.MAX_ITEMS + len(exclude))
            candidates += store.search(query, top_k=top_k, where=where, include_distances=True)

        excluded = set(exclude)
        return [
            {"id": c["id"], "content": c["content"], "date": c["metadata"].get("created_at", "")[:10]}
            for c in relevance.pick(query, [c for c in candidates if c["id"] not in excluded], documents)
        ]

    def search_by_type(
        self,
        entity_type: str,
        query: Optional[str] = None,
        top_k: int = 10
    ) -> List[Dict]:
        """
        按类型检索实体

        - 无 query：直接从数据库按类型过滤，不需要向量编码器
        - 有 query：使用向量语义搜索，需要编码器就绪
        """
        store = self.user_store if entity_type in self.USER_LEVEL_TYPES else self.project_store

        # Episode 使用 "completed" 状态（已归档），其他实体使用 "active" 状态
        status = "completed" if entity_type == "Episode" else "active"

        if query:
            # 有 query 时使用语义搜索，需要编码器
            results = store.search(
                query,
                top_k=top_k,
                where={"$and": [{"type": entity_type}, {"status": status}]}
            )
        else:
            # 无 query 时直接按类型过滤，不需要编码器
            results = store.get_by_type(entity_type, limit=top_k, status=status)

        return results

    def get_episode_detail(self, episode_id: str) -> Optional[Dict]:
        """获取情景详情（按 ID 查询，不需要向量编码器）"""
        # 按 ID 查询使用 ChromaDB 的 get() 方法，不需要向量编码器
        episode = self.project_store.get(episode_id)
        if not episode:
            return None

        # 获取关联的消息
        messages = self.sessions.messages(episode_id)

        # 获取关联的实体
        same_session = []
        session_id = episode["metadata"].get("session_id")
        if session_id:
            same_session = sorted(
                (
                    {"id": e["id"], "title": e["metadata"]["title"], "created_at": e["metadata"]["created_at"]}
                    for e in self.project_store.get_by_type("Episode", limit=None, status="completed")
                    if e["metadata"].get("session_id") == session_id and e["id"] != episode_id
                ),
                key=lambda e: e["created_at"],
            )

        entity_ids = episode["metadata"].get("entity_ids", "").split(",")
        entities = []
        for eid in entity_ids:
            if eid:
                ent = self.project_store.get(eid) or self.user_store.get(eid)
                if ent:
                    entities.append(ent)

        return {
            **episode,
            "messages": messages,
            "entities": entities,
            "same_session_episodes": same_session
        }

    # ==================== 日志管理 ====================

    def lock(self):
        return self.sessions.lock()

    @locked
    def clear_message_cache(self) -> Dict:
        """清空消息缓存日志"""
        lines_before = 0
        if self.cache_file.exists():
            with open(self.cache_file, 'r', encoding='utf-8') as f:
                lines_before = sum(1 for _ in f)
            # 清空文件
            with open(self.cache_file, 'w', encoding='utf-8') as f:
                pass

        return {
            "status": "cleared",
            "lines_removed": lines_before,
            "file": str(self.cache_file)
        }

    @locked
    def cleanup_old_messages(self, days: int = 7) -> Dict:
        """
        清理超过指定天数的消息缓存

        Args:
            days: 保留最近 N 天的消息，默认 7 天
        """
        if not self.cache_file.exists():
            return {"status": "no_cache_file", "removed": 0, "kept": 0}

        cutoff = datetime.now().timestamp() - (days * 24 * 3600)
        kept_messages = []
        removed_count = 0

        with open(self.cache_file, 'r', encoding='utf-8') as f:
            for line in f:
                try:
                    msg = json.loads(line)
                    msg_time = datetime.fromisoformat(msg["timestamp"]).timestamp()
                    if msg_time > cutoff:
                        kept_messages.append(line)
                    else:
                        removed_count += 1
                except (json.JSONDecodeError, KeyError):
                    # 保留无法解析的行（避免数据丢失）
                    kept_messages.append(line)

        # 重写文件
        with open(self.cache_file, 'w', encoding='utf-8') as f:
            f.writelines(kept_messages)

        return {
            "status": "cleaned",
            "days_kept": days,
            "removed": removed_count,
            "kept": len(kept_messages)
        }

    def list_all_episodes(
        self,
        order: str = "desc",
        limit: Optional[int] = 100
    ) -> List[Dict]:
        """
        列出所有情景（按时间排序，不依赖语义搜索）

        Args:
            order: 排序方式，"desc"（最新在前）或 "asc"（最早在前）
            limit: 返回数量限制
        """
        # 直接从向量存储获取所有 Episode 类型的记录
        all_episodes = self.project_store.get_by_type(
            "Episode",
            limit=None,  # 存储不按时间排，必须全取出来再排序
            status="completed"
        )

        # 按创建时间排序
        def get_created_at(ep):
            created = ep.get("metadata", {}).get("created_at", "")
            try:
                return datetime.fromisoformat(created).timestamp()
            except (ValueError, TypeError):
                return 0

        sorted_episodes = sorted(
            all_episodes,
            key=get_created_at,
            reverse=(order == "desc")
        )

        return sorted_episodes[:limit]

    # ==================== 统计 ====================

    def get_stats(self) -> Dict:
        """获取记忆统计"""
        episode = self.current_episode
        # 统计各类型实体数量
        pending_by_type = {}
        for p in self.pending_entities:
            t = p.get("type", "Unknown")
            pending_by_type[t] = pending_by_type.get(t, 0) + 1

        return {
            "project": {
                "path": str(self.project_path),
                "count": self.project_store.count()
            },
            "user": {
                "path": str(self.user_path),
                "count": self.user_store.count()
            },
            "current_episode": episode["title"] if episode else None,
            "current_messages": len(self.current_messages),
            "pending_entities": {
                "total": len(self.pending_entities),
                "by_type": pending_by_type
            },
            "auto_confirm_threshold": self.AUTO_CONFIRM_THRESHOLD,
            "encoder_ready": is_encoder_ready(),
            "_tip": "encoder_ready=false 时，语义搜索不可用，但按 ID/类型查询仍可工作"
        }

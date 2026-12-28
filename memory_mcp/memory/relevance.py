"""
判断哪些记忆值得主动递给 Claude

宁缺毋滥：闲聊一句"可以"不该带出任何东西。
分数 = 语义相似度；另外，和问题有相同少见词（M1、身体）的加分，
因为短句的语义分普遍偏低。数值用真实记忆校准过，换向量模型后要重新校准。
"""

import re
from typing import Dict, List, Set

MIN_SCORE = 0.42
SHARED_TERM_BONUS = 0.12
MAX_GAP_FROM_BEST = 0.15  # 比最相关的差太多就不要
MAX_ITEMS = 4


def terms(text: str) -> Set[str]:
    """英文数字按词，中文按相邻两字"""
    text = text.lower()
    found = {w for w in re.findall(r"[a-z0-9]+", text) if len(w) >= 2}
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        found.update(run[i:i + 2] for i in range(len(run) - 1))
    return found


def rare_terms(query: str, documents: List[str]) -> Set[str]:
    """问题里只在少数记忆中出现的词；到处都有的词说明不了什么"""
    limit = max(3, len(documents) // 10)
    document_terms = [terms(d) for d in documents]
    return {t for t in terms(query) if 0 < sum(t in d for d in document_terms) <= limit}


def pick(query: str, candidates: List[Dict], documents: List[str]) -> List[Dict]:
    """candidates 带 distance（余弦距离）；documents 是全部记忆的正文，用来看哪些词少见"""
    rare = rare_terms(query, documents)
    scored = []
    for c in candidates:
        score = 1 - c["distance"] + (SHARED_TERM_BONUS if rare & terms(c["content"]) else 0)
        if score >= MIN_SCORE:
            scored.append((score, c))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [c for score, c in scored[:MAX_ITEMS] if score >= scored[0][0] - MAX_GAP_FROM_BEST]

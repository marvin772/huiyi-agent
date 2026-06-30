"""引用辅助：在知识库里按关键词（bigram 重叠）匹配相关笔记 + 生成参考文献。

中文没有空格分词，用 bigram（二字片段）重叠度做轻量相关性打分，无需外部依赖/模型。
参考文献基于笔记现有字段（标题、年份）尽力生成；个人笔记缺作者/出版信息，格式为简化版。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

_CLEAN = re.compile(r"[\s\W_]+", re.UNICODE)


def _norm(s: str) -> str:
    return _CLEAN.sub("", (s or "")).lower()


def _bigrams(s: str) -> set:
    s = _norm(s)
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def match_entries(query: str, entries: List[Dict[str, Any]], limit: int = 6) -> List[Dict[str, Any]]:
    """entries: 含 title/summary/key_points/tags 的 dict 列表。返回按相关度排序的子集。"""
    qb = _bigrams(query)
    if not qb:
        return []
    scored = []
    for e in entries:
        text = " ".join(filter(None, [e.get("title"), e.get("summary"), e.get("key_points"), e.get("tags")]))
        score = len(qb & _bigrams(text))
        if score > 0:
            scored.append((score, e))
    scored.sort(key=lambda x: -x[0])
    return [e for _, e in scored[:limit]]


def citations(title: str, year) -> Dict[str, str]:
    """生成多种简化参考文献格式。

    个人知识库条目经常缺作者、期刊、卷期和 DOI；这里不编造元数据，只把已有标题/年份
    包装成可继续编辑的格式底稿。
    """
    title = (title or "未命名笔记").strip()
    y = str(year or "")
    return {
        "gbt7714": f"{title}[EB/OL]. 会意知识库, {y}.",
        "apa": f"{title}. ({y}). 会意知识库.",
        "mla": f"“{title}.” 会意知识库, {y}.",
        "chicago": f"“{title}.” 会意知识库. {y}.",
        "harvard": f"{title} ({y}) 会意知识库.",
        "ieee": f"[1] “{title},” 会意知识库, {y}.",
        "nature": f"{title}. 会意知识库 ({y}).",
        "elsevier": f"{title}. 会意知识库, {y}.",
        "management_science": f"{title}. {y}. 会意知识库.",
    }

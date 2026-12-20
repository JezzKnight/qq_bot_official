"""表情包元数据：清单解析、名称解析、目录格式化（纯函数，便于单测）。

文件本体留在磁盘；本模块不碰 IO（除读取 manifest），也不依赖 NoneBot。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# 注入目录时的上限：几十张也够用，超过再考虑检索
CATALOG_LIMIT = 30
_MIN_TERM_LENGTH = 2


@dataclass(frozen=True)
class StickerMeta:
    file: str
    name: str
    tags: tuple[str, ...] = field(default_factory=tuple)
    description: str = ""


class StickerManifestError(Exception):
    """stickers.yaml 格式非法。"""


def load_manifest(path: str | Path) -> tuple[list[StickerMeta], set[str]]:
    """读取清单，返回 (表情列表, 排除文件名集合)。文件缺失时返回空清单。"""
    manifest = Path(path)
    if not manifest.is_file():
        return [], set()
    try:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        msg = f"stickers.yaml 解析失败: {exc}"
        raise StickerManifestError(msg) from exc
    if not isinstance(data, dict):
        msg = "stickers.yaml 顶层必须是映射（mapping）"
        raise StickerManifestError(msg)

    excluded = {str(x) for x in (data.get("exclude") or [])}
    metas: list[StickerMeta] = []
    for item in data.get("stickers") or []:
        if not isinstance(item, dict) or not item.get("file"):
            msg = "stickers 条目缺少 file"
            raise StickerManifestError(msg)
        metas.append(
            StickerMeta(
                file=str(item["file"]).strip(),
                name=str(item.get("name") or Path(item["file"]).stem).strip(),
                tags=tuple(
                    str(t).strip() for t in (item.get("tags") or []) if str(t).strip()
                ),
                description=str(item.get("description") or "").strip(),
            )
        )
    return metas, excluded


def resolve(rows: list[dict], query: str) -> dict | None:
    """按名称精确 → 标签精确 → 名称包含 的顺序解析；未命中返回 None。"""
    q = (query or "").strip().lower()
    if not q:
        return None
    for row in rows:
        if str(row.get("name", "")).strip().lower() == q:
            return row
    for row in rows:
        if any(str(tag).lower() == q for tag in (row.get("tags") or [])):
            return row
    for row in rows:
        if q in str(row.get("name", "")).lower():
            return row
    return None


_TOKEN_RE = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _normalize_text(value: object) -> str:
    return str(value or "").strip().lower()


def _text_terms(text: str) -> set[str]:
    """提取 ASCII 词与中文片段/二元组，用于不依赖模型的轻量匹配。"""
    terms: set[str] = set()
    for token in _TOKEN_RE.findall(_normalize_text(text)):
        if _CJK_RE.fullmatch(token):
            terms.add(token)
            if len(token) > 1:
                terms.update(token[i : i + 2] for i in range(len(token) - 1))
        elif token:
            terms.add(token)
    return terms


def _row_tags(row: dict) -> list[str]:
    raw_tags = row.get("tags") or []
    if isinstance(raw_tags, str):
        raw_tags = [raw_tags]
    return [tag for tag in (_normalize_text(t) for t in raw_tags) if tag]


def _source_priority(row: dict) -> int:
    source = _normalize_text(row.get("source") or "manual")
    return 0 if source == "manual" else 1


def _usage_count(row: dict) -> int:
    try:
        return int(row.get("usage_count") or 0)
    except (TypeError, ValueError):
        return 0


def _sticker_score(row: dict, query: str, query_terms: set[str]) -> float:
    """只按明确字段重叠计分；无重合返回 0，不伪造匹配。"""
    name = _normalize_text(row.get("name"))
    tags = _row_tags(row)
    description = _normalize_text(row.get("description"))
    score = 0.0

    if name == query:
        score += 1000
    elif query in name:
        score += 320
    elif len(name) >= _MIN_TERM_LENGTH and name in query:
        score += 260

    if any(tag == query for tag in tags):
        score += 520
    if any(query in tag for tag in tags):
        score += 220
    if any(len(tag) >= _MIN_TERM_LENGTH and tag in query for tag in tags):
        score += 180

    if query in description:
        score += 140

    name_terms = _text_terms(name)
    tag_terms: set[str] = set()
    for tag in tags:
        tag_terms.update(_text_terms(tag))
    description_terms = _text_terms(description)

    score += len(query_terms & name_terms) * 40
    score += len(query_terms & tag_terms) * 30
    score += len(query_terms & description_terms) * 16
    return score


def rank_stickers(rows: list[dict], query: str, limit: int = 12) -> list[dict]:
    """按名称/标签/描述与查询的重合度稳定排序，最多返回 limit 条。

    query 为空时回退到手动/常用表情（manual 优先，其次使用次数）。
    非空查询只返回有实际文本重合的条目，不制造无关匹配。
    """
    if limit <= 0:
        return []
    eligible = [
        (index, row) for index, row in enumerate(rows) if row.get("enabled", True)
    ]
    normalized_query = _normalize_text(query)

    if not normalized_query:
        eligible.sort(
            key=lambda item: (
                _source_priority(item[1]),
                -_usage_count(item[1]),
                item[0],
            )
        )
        return [row for _, row in eligible[:limit]]

    query_terms = _text_terms(normalized_query)
    scored = [
        (
            _sticker_score(row, normalized_query, query_terms),
            index,
            row,
        )
        for index, row in eligible
    ]
    matched = [item for item in scored if item[0] > 0]
    matched.sort(
        key=lambda item: (
            -item[0],
            _source_priority(item[2]),
            -_usage_count(item[2]),
            item[1],
        )
    )
    return [row for _, _, row in matched[:limit]]


def format_catalog(rows: list[dict], *, limit: int = CATALOG_LIMIT) -> str:
    """生成注入给模型的表情包目录。"""
    usable = [r for r in rows if r.get("enabled", True)][:limit]
    if not usable:
        return ""
    lines = [
        "## 表情包",
        "需要发表情时先按当前意图调用 search_stickers(query=...) 检索，",
        "再从上文目录或检索结果中选名称，调用 send_sticker(name=...)；",
        "name 必须使用完整名称，每轮最多一次，会在你这段文字之后发出。",
    ]
    for row in usable:
        tags = "、".join(row.get("tags") or [])
        desc = row.get("description") or ""
        tail = f"（{desc}）" if desc else ""
        tag_text = f" [{tags}]" if tags else ""
        lines.append(f"- {row['name']}{tag_text}{tail}")
    return "\n".join(lines)

"""GBF 更新记录查询：某一天更新了哪些角色 / 武器 / 召唤石。

数据来自 wiki 的 ``News/YYYY/MMDD`` 页面（由 huijiwiki 包解析入库），这里负责
把 id 反查成名字与属性、拼成给模型看的结构化描述，并给出该发哪几张缩略图。

问的日期还没入库时，实时抓一页（1 次请求）补上再回答——历史新闻不需要预先
回填 600 多页。
"""

from __future__ import annotations

import logging
import re
from datetime import date as _date
from typing import TYPE_CHECKING, Any

from huijiwiki import WikiClient, get_game
from huijiwiki.feeds.news import fetch_news_day

from qq_bot.gbf.labels import ELEMENTS, RARITIES, WEAPON_KINDS

if TYPE_CHECKING:
    import asyncpg

logger = logging.getLogger(__name__)

#: 2019 年才有「更新记录」页面
EARLIEST_YEAR = 2019
#: 一次最多展开多少条（图片上限固定 4 张，与工具层一致）
MAX_IMAGES = 4

_DATE_RE = re.compile(r"(\d{4})\D{1,2}(\d{1,2})\D{1,2}(\d{1,2})")


def normalize_date(text: str) -> str | None:
    """把 ``2026-11-28`` / ``2026年11月28日`` / ``2026/11/28`` 归一成 ISO 日期。"""
    match = _DATE_RE.search(text or "")
    if match is None:
        return None
    try:
        parsed = _date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None
    return parsed.isoformat()


_KIND_LABELS = {
    "portrait": "立绘",
    "form": "形态",
    "uncap": "上限解放",
    "balance": "平衡性调整",
    "skin": "皮肤",
    "job": "职业",
    "quest": "任务",
    "raid": "副本",
}


def _label(mapping: dict[str, str], value: Any) -> str:
    text = str(value or "").strip()
    return mapping.get(text, text)


_RESOLVE_SQL = """
SELECT i.section, i.section_sort, i.sort, i.kind, i.item_id, i.count, i.label,
       c.name AS char_name, c.element AS char_element, c.rarity AS char_rarity,
       c.title_jp AS char_title,
       i.name_hint, i.variant,
       w.name AS weapon_name, w.element AS weapon_element,
       w.rarity AS weapon_rarity, w.category AS weapon_category,
       w.kind AS weapon_kind,
       s.name AS summon_name, s.element AS summon_element,
       s.rarity AS summon_rarity
FROM gbf_news_item i
LEFT JOIN gbf_character c ON c.character_id = i.item_id
LEFT JOIN gbf_weapon w ON w.weapon_id = i.item_id
LEFT JOIN gbf_summon s ON s.summon_id = i.item_id
WHERE i.news_date = $1
ORDER BY i.section_sort, i.sort
"""


async def latest_date(pool: asyncpg.Pool, *, allow_live: bool = True) -> str | None:
    """库里最新的更新日期；库里还没有新闻时问一次 wiki。"""
    value = await pool.fetchval(
        "SELECT to_char(max(news_date), 'YYYY-MM-DD') FROM gbf_news_page"
    )
    if value:
        return str(value)
    if not allow_live:
        return None
    from huijiwiki.feeds.news import latest_news_dates

    client = WikiClient(get_game("gbf"))
    try:
        dates = await latest_news_dates(client, limit=1)
    except Exception:  # 网络问题不该让工具崩
        logger.warning("查询最新更新日期失败", exc_info=True)
        return None
    finally:
        await client.aclose()
    return dates[0] if dates else None


async def read_news(pool: asyncpg.Pool, day: str) -> dict[str, Any] | None:
    """读一天的更新记录，条目已按 id 反查出名字与属性。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(_RESOLVE_SQL, _date.fromisoformat(day))
    if not rows:
        return None

    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for row in rows:
        if current is None or current["title"] != row["section"]:
            current = {"title": row["section"], "items": []}
            sections.append(current)
        current["items"].append(_item_from_row(row))
    return {"date": day, "sections": sections}


def _item_from_row(row: Any) -> dict[str, Any]:
    kind = row["kind"]
    item: dict[str, Any] = {
        "kind": kind,
        "id": row["item_id"],
        "count": row["count"],
        "label": row["label"],
        "name_hint": row["name_hint"],
        "variant": row["variant"],
        "resolved": False,
    }
    if kind == "skin":
        # 皮肤不再入库，只能用页面上的名字提示（多数情况 wiki 也没写）。
        hint = str(row["name_hint"] or "").strip()
        if hint:
            item.update(
                {"resolved": True, "name": hint, "category": "", "character": ""}
            )
    elif (
        kind in {"character", "portrait", "form", "uncap", "balance"}
        and row["char_name"]
    ):
        item.update(
            {
                "resolved": True,
                "name": row["char_name"],
                "element": row["char_element"],
                "rarity": row["char_rarity"],
                "title": row["char_title"],
                "tag": _KIND_LABELS.get(kind, ""),
            }
        )
    elif kind in {"weapon", "uncap"} and row["weapon_name"]:
        item.update(
            {
                "resolved": True,
                "name": row["weapon_name"],
                "element": _label(ELEMENTS, row["weapon_element"]),
                "rarity": _label(RARITIES, row["weapon_rarity"]),
                "category": row["weapon_category"],
                "weapon_kind": _label(WEAPON_KINDS, row["weapon_kind"]),
                "tag": _KIND_LABELS.get(kind, ""),
            }
        )
    elif kind == "summon" and row["summon_name"]:
        item.update(
            {
                "resolved": True,
                "name": row["summon_name"],
                "element": _label(ELEMENTS, row["summon_element"]),
                "rarity": _label(RARITIES, row["summon_rarity"]),
            }
        )
    elif kind in {"job", "quest"}:
        item.update({"resolved": True, "name": row["label"], "tag": _KIND_LABELS[kind]})
    elif kind == "raid":
        item.update({"resolved": True, "name": f"副本 #{row['item_id']}"})
    elif kind in {"text", "misc"}:
        item.update({"resolved": True, "name": row["label"], "text": True})
    return item


async def ingest_news_day(pool: asyncpg.Pool, day: str) -> dict[str, Any] | None:
    """实时抓一天的新闻页、入库，再按统一格式读出来。"""
    from huijiwiki.db import save_news_day

    client = WikiClient(get_game("gbf"))
    try:
        record, page = await fetch_news_day(client, day)
    finally:
        await client.aclose()
    await save_news_day(pool, record)
    logger.info("实时补抓更新记录 %s（%s）", page, day)
    return await read_news(pool, day)


async def get_news(
    pool: asyncpg.Pool, day: str, *, allow_live: bool = True
) -> tuple[dict[str, Any] | None, bool]:
    """取某天的更新记录；库里没有时按需实时抓。

    返回（记录, 是否实时抓取）。``allow_live=False`` 时只读库。
    """
    cached = await read_news(pool, day)
    if cached is not None or not allow_live:
        return cached, False
    if int(day[:4]) < EARLIEST_YEAR:
        return None, False
    try:
        return await ingest_news_day(pool, day), True
    except Exception:  # 抓取失败不该让工具崩，交给上层回「没找到」
        logger.warning("实时抓取更新记录失败 %s", day, exc_info=True)
        return None, False


def describe(day: dict[str, Any]) -> str:
    """把一天的数据拼成给模型看的要点（模型自己组织语言，这里只给事实）。"""
    lines = [f"{day['date']} 的更新记录："]
    for section in day["sections"]:
        items = section["items"]
        lines.append(f"【{section['title']}】{_section_count(items)}")
        if items and items[0]["kind"] == "misc":
            continue  # 数量已写在分节标题里，没有名字可展开
        lines.extend(f"- {_item_line(item)}" for item in items)
    return "\n".join(lines)


def _section_count(items: list[dict[str, Any]]) -> str:
    if not items:
        return "0"
    if items[0]["kind"] == "misc":
        return f"{sum(int(item.get('count') or 1) for item in items)} 个"
    return f"{len(items)} 个"


def _item_line(item: dict[str, Any]) -> str:
    if item.get("text"):
        return str(item.get("label") or item.get("name") or "")
    if not item.get("resolved"):
        return f"{_kind_name(item['kind'])}（id {item['id']}，资料同步中）"
    head = "，".join(_head_parts(item))
    extra = _extra_parts(item)
    return head + (f"（{'，'.join(extra)}）" if extra else "")


def _head_parts(item: dict[str, Any]) -> list[str]:
    parts = [str(item["name"])]
    if item.get("character"):
        parts.append(f"（{item['character']}）")
    parts.extend(filter(None, (item.get("element"), item.get("rarity"))))
    return [str(part) for part in parts]


def _extra_parts(item: dict[str, Any]) -> list[str]:
    extra = [str(item["tag"])] if item.get("tag") else []
    if item["kind"] in {"weapon", "uncap"}:
        if item.get("category"):
            extra.append(f"{item['category']}武器")
        if item.get("weapon_kind"):
            extra.append(str(item["weapon_kind"]))
    if item.get("title"):
        extra.append(f"称号「{item['title']}」")
    return extra


def _kind_name(kind: str) -> str:
    return {
        "character": "角色",
        "weapon": "武器",
        "summon": "召唤石",
        "skin": "皮肤",
        "portrait": "立绘",
        "form": "形态",
        "uncap": "上限解放",
        "balance": "平衡性调整",
        "job": "职业",
        "raid": "副本",
        "quest": "任务",
        "text": "说明",
        "misc": "其他",
    }.get(kind, kind)


def item_thumb_target(item: dict[str, Any]) -> dict[str, Any] | None:  # noqa: PLR0911 - 分派表
    """条目 → 取哪张缩略图（kind/id/variant）；没有图的返回 None。"""
    kind = item["kind"]
    item_id = item.get("id")
    if item_id is None or not item.get("resolved"):
        return None
    number = int(item_id)
    if kind == "portrait":
        # ``pos=81`` 才是「额外立绘」，其余（如形态的 ``_st2``）都按主立绘取图
        variant = item.get("variant")
        return {
            "kind": "character",
            "id": number,
            "variant": int(variant) if variant == "81" else 1,
        }
    if kind in {"character", "form", "balance"}:
        return {"kind": "character", "id": number, "variant": 1}
    if kind == "uncap":
        if str(number).startswith("3"):
            return {"kind": "character", "id": number, "variant": 1}
        return {"kind": "weapon", "id": number, "variant": None}
    if kind in {"weapon", "summon"}:
        return {"kind": kind, "id": number, "variant": None}
    return None


def thumb_targets(
    day: dict[str, Any], *, limit: int = MAX_IMAGES
) -> list[dict[str, Any]]:
    """该发哪些缩略图：角色优先，其次武器 / 召唤石，最多 ``limit`` 张。"""
    order = {"character": 0, "weapon": 1, "summon": 2}
    targets: list[dict[str, Any]] = []
    for section in day["sections"]:
        for item in section["items"]:
            target = item_thumb_target(item)
            if target is not None:
                targets.append(target)
    targets.sort(key=lambda t: order.get(str(t["kind"]), 9))
    return targets[:limit]

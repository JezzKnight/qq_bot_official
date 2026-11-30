# ruff: noqa: E501   # 工具描述与字段说明含中文长句，行宽超过 88 属有意为之
"""GBF 数据查询工具：按名字查角色/武器/召唤石，取说明文字 + 缩略图。

数据来自 PostgreSQL 的 ``gbf_character`` / ``gbf_weapon`` / ``gbf_summon``
（由 ``huijiwiki --game gbf load`` 灌入），图片本地或 Silo 取。工具只入队图片，
handler 在文字回复之后发出，保证"先说结论，再附图"。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

import anyio

from qq_bot.gbf.images import fetch_thumb
from qq_bot.gbf.labels import ELEMENTS, RARITIES, WEAPON_KINDS
from qq_bot.gbf.news import (
    describe,
    get_news,
    latest_date,
    normalize_date,
    thumb_targets,
)
from qq_bot.gbf.news_card import font_file, render_news_card
from qq_bot.gbf.query import (
    fetch_character,
    fetch_item,
    find_character,
    find_item,
)
from qq_bot.services.gbf_config import get_gbf_config
from qq_bot.services.memory_writing import get_memory

from .context import queue_image
from .registry import register_tool

if TYPE_CHECKING:
    from huijiwiki.services.gbf_config import GbfConfig

_DESC_LIMIT = 120
_CARD_THUMB_LIMIT = 10

logger = logging.getLogger(__name__)


def _num(value: Any) -> bool:
    """数值字段是否有效（wiki 里空值/0 都表示没有，不展示）。"""
    try:
        return float(str(value).replace(",", "")) > 0
    except (TypeError, ValueError):
        return False


def _label(mapping: dict[str, str], value: Any) -> str:
    text = str(value or "").strip()
    return mapping.get(text, text)


def _clip(text: Any, limit: int = _DESC_LIMIT) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def format_character(row: dict[str, Any]) -> str:
    """角色：基本信息 + 奥义/技能/被动（各截断）。"""
    title = row.get("title_jp") or ""
    head = f"## {row.get('name') or ''}"
    if title:
        head += f"（{title}）"
    lines = [
        head,
        f"- 属性/稀有度：{_label(ELEMENTS, row.get('element'))} / {_label(RARITIES, row.get('rarity'))}",
    ]
    if row.get("cv"):
        lines.append(f"- 声优：{row['cv']}")
    stats = []
    if _num(row.get("max_hp")):
        stats.append(f"HP {row['max_hp']}")
    if _num(row.get("max_atk")):
        stats.append(f"攻击 {row['max_atk']}")
    if _num(row.get("flb_hp")) or _num(row.get("flb_atk")):
        stats.append(f"满破 {row.get('flb_hp') or '-'}/{row.get('flb_atk') or '-'}")
    if stats:
        lines.append("- " + "，".join(stats))

    abilities = row.get("abilities") or []
    for kind, label in (("ougi", "奥义"), ("skill", "技能"), ("passive", "被动")):
        items = [item for item in abilities if item.get("kind") == kind]
        if not items:
            continue
        lines.append(f"### {label}")
        for item in items:
            name = item.get("name_chs") or item.get("name_jp") or "（未命名）"
            cd = f"（CD {item['cooldown']}）" if item.get("cooldown") else ""
            desc = _clip(item.get("description"))
            lines.append(f"- {name}{cd}：{desc}" if desc else f"- {name}{cd}")
    return "\n".join(lines)


def format_weapon(row: dict[str, Any]) -> str:
    """武器：属性/种类 + 满破数值 + 技能名列表。"""
    head = f"## {row.get('name') or ''}"
    if row.get("series_name"):
        head += f"（{row['series_name']} 系列）"
    lines = [
        head,
        f"- 属性/种类/稀有度：{_label(ELEMENTS, row.get('element'))} / {_label(WEAPON_KINDS, row.get('kind'))} / {_label(RARITIES, row.get('rarity'))}",
    ]
    stats = []
    if _num(row.get("max_hp")) or _num(row.get("max_atk")):
        stats.append(
            f"0破 HP {row.get('max_hp') or '-'} / 攻 {row.get('max_atk') or '-'}"
        )
    if _num(row.get("evo4_hp")) or _num(row.get("evo4_atk")):
        stats.append(
            f"4★ HP {row.get('evo4_hp') or '-'} / 攻 {row.get('evo4_atk') or '-'}"
        )
    if _num(row.get("evo5_hp")) or _num(row.get("evo5_atk")):
        stats.append(
            f"5★ HP {row.get('evo5_hp') or '-'} / 攻 {row.get('evo5_atk') or '-'}"
        )
    if stats:
        lines.append("- " + "；".join(stats))
    skills = row.get("skill_names") or []
    if skills:
        lines.append("### 武器技能")
        lines.extend(f"- {name}" for name in skills)
    return "\n".join(lines)


def format_summon(row: dict[str, Any]) -> str:
    """召唤石：属性/稀有度 + 满破数值 + 召唤效果。"""
    head = f"## {row.get('name') or ''}"
    lines = [
        head,
        f"- 属性/稀有度/类别：{_label(ELEMENTS, row.get('element'))} / {_label(RARITIES, row.get('rarity'))} / {row.get('category') or '-'}",
    ]
    if row.get("cv"):
        lines.append(f"- 声优：{row['cv']}")
    stats = []
    if _num(row.get("max_hp")) or _num(row.get("max_atk")):
        stats.append(
            f"0破 HP {row.get('max_hp') or '-'} / 攻 {row.get('max_atk') or '-'}"
        )
    data = row.get("data") or {}
    evo4_hp, evo4_atk = data.get("evo4_hp"), data.get("evo4_atk")
    if _num(evo4_hp) or _num(evo4_atk):
        stats.append(f"4★ HP {evo4_hp or '-'} / 攻 {evo4_atk or '-'}")
    tr_hp, tr_atk = data.get("transcendence_hp"), data.get("transcendence_atk")
    if _num(tr_hp) or _num(tr_atk):
        stats.append(f"终突 HP {tr_hp or '-'} / 攻 {tr_atk or '-'}")
    if stats:
        lines.append("- " + "；".join(stats))
    effect = data.get("skill_name_cn") or data.get("skill_name_jp") or ""
    if effect:
        lines.append(f"- 召唤效果：{_clip(effect, 200)}")
    return "\n".join(lines)


@register_tool(
    name="gbf_lookup",
    description=(
        "查询《碧蓝幻想》(GBF) 的角色、武器、召唤石资料，数据来自中文 wiki 的结构化表。\n\n"
        "## 何时调用\n"
        "用户问某个 GBF 角色/武器/召唤石的名字、属性、技能、奥义、满破数值、声优时调用。"
        "名字支持中文/日文/英文与常用昵称。\n\n"
        "## 规则\n"
        "- 返回的是 wiki 上的事实数据，回答时以此为准，不要凭模型记忆补充。\n"
        "- 名字对应多个版本时，工具只回版本清单和几张缩略图，不会展开资料；"
        "先把清单转述给对方并问是哪个版本，等对方确认再带 element 重新查。\n"
        "- 只有对方问「是谁 / 长什么样 / 要图」时才附带缩略图；已在聊技能、配队、"
        "强度这类细节时传 with_image=false，别重复发同一张头像。\n"
        "- 图会跟在这条文字后面自动发出；正文里不要写「图片已发送」之类的话，"
        "也不要描述图片内容。\n"
        "- 查不到就直说没找到，不要编。\n"
    ),
    parameters={
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["character", "weapon", "summon"],
                "description": "查询对象：character=角色，weapon=武器，summon=召唤石",
            },
            "name": {
                "type": "string",
                "description": "名字或昵称，例如「莉莉」「禁圣之魔腕」「柔风兔」",
            },
            "element": {
                "type": "string",
                "enum": ["火", "水", "土", "风", "光", "暗"],
                "description": (
                    "可选：同名角色有多个属性版本时用来收窄。"
                    "用户说「风的那只」「水的」时传对应属性，只传中文属性名。"
                ),
            },
            "rarity": {
                "type": "string",
                "enum": ["SSR", "SR", "R"],
                "description": "可选：用户用稀有度区分版本时传（如「水SR」）。",
            },
            "with_image": {
                "type": "boolean",
                "description": (
                    "是否附带缩略图，默认 true。只在对方问「是谁 / 长什么样 / 看看」时用 true；"
                    "只是追问技能、配队、强度这类细节时传 false，避免重复发图。"
                ),
            },
        },
        "required": ["kind", "name"],
    },
)
async def gbf_lookup(
    kind: str,
    name: str,
    element: str | None = None,
    rarity: str | None = None,
    *,
    with_image: bool = True,
) -> str:
    """查询 GBF 角色 / 武器 / 召唤石，返回文字资料并附带缩略图"""
    repo = await get_memory()
    if repo is None:
        return "GBF 数据库暂时不可用"
    pool = repo.pool
    if kind == "character":
        return await _lookup_character(
            pool, name, element, rarity, with_image=with_image
        )
    if kind in {"weapon", "summon"}:
        return await _lookup_item(pool, kind, name, with_image=with_image)
    return f"不支持的类型：{kind}"


async def _lookup_character(
    pool: Any,
    name: str,
    element: str | None,
    rarity: str | None,
    *,
    with_image: bool,
) -> str:
    rows = await find_character(pool, name, element=element, rarity=rarity)
    if not rows:
        hint = "".join(filter(None, [element, rarity]))
        hint = f"（{hint}）" if hint else ""
        return f"wiki 数据里没有找到角色「{name}」{hint}"
    if len(rows) > 1:
        if with_image:
            await _queue_character_thumbs(get_gbf_config(), rows, limit=4)
        return _variant_question(name, rows)

    item_id = int(rows[0]["character_id"])
    record = await fetch_character(pool, item_id)
    text = format_character(record) if record else ""
    image = (
        await fetch_thumb(get_gbf_config(), "character", item_id, 1)
        if with_image
        else None
    )
    if image:
        queue_image(f"gbf-character-{item_id}.jpg", image)
    return text or f"没有取到「{name}」的详细资料"


async def _lookup_item(pool: Any, kind: str, name: str, *, with_image: bool) -> str:
    rows = await find_item(pool, kind, name)
    if not rows:
        what = "武器" if kind == "weapon" else "召唤石"
        return f"wiki 数据里没有找到{what}「{name}」"
    item_id = int(rows[0]["item_id"])
    record = await fetch_item(pool, kind, item_id)
    formatter = format_weapon if kind == "weapon" else format_summon
    text = formatter(record or {})
    if len(rows) > 1:
        others = "、".join(
            f"{row.get('name') or ''}({_label(ELEMENTS, row.get('element'))}"
            f"{_label(RARITIES, row.get('rarity'))})"
            for row in rows[1:4]
        )
        text += f"\n\n（还有相近条目：{others}）"
    image = await fetch_thumb(get_gbf_config(), kind, item_id) if with_image else None
    if image:
        queue_image(f"gbf-{kind}-{item_id}.jpg", image)
    return text or f"没有取到「{name}」的详细资料"


def _variant_question(name: str, rows: list[dict[str, Any]]) -> str:
    """同名多版本时只给清单，不展开任何一版的资料。"""
    lines = [f"「{name}」在 wiki 里有 {len(rows)} 个版本："]
    lines.extend(
        f"- {_label(ELEMENTS, row.get('element'))}"
        f"{_label(RARITIES, row.get('rarity'))}"
        f" {row.get('name') or ''}（{row.get('title_jp') or '无日文头衔'}）"
        for row in rows
    )
    lines.append("你要问哪个版本？")
    return "\n".join(lines)


async def _queue_character_thumbs(
    config: GbfConfig, rows: list[dict[str, Any]], limit: int = 3
) -> None:
    """命中多个版本时每个版本各发一张缩略图，让用户自己认。"""
    picked = rows[:limit]
    images = await asyncio.gather(
        *(
            fetch_thumb(config, "character", int(row["character_id"]), 1)
            for row in picked
        )
    )
    for row, image in zip(picked, images, strict=True):
        if image:
            queue_image(f"gbf-character-{int(row['character_id'])}.jpg", image)


@register_tool(
    name="gbf_news",
    description=(
        "查询《碧蓝幻想》(GBF) 某一天更新了哪些角色、武器、召唤石。\n\n"
        "## 何时调用\n"
        "用户问「X月X日更新了什么」「那天出了什么新角色/新武器」「最近更新了什么」时调用。"
        "日期支持 2026-11-28、2026年11月28日、11/28 等写法；问「最近」时留空。\n\n"
        "## 规则\n"
        "- 工具只给事实清单（名字、属性、稀有度、武器类别），用你自己的话概括这一天"
        "更新了什么，比如几件、什么类型、是不是活动武器或泳装系列；不要逐条照念字段。\n"
        "- 图会跟在文字后面自动发；正文里不要写「图片已发送」，也不要描述图片内容。\n"
        "- wiki 没有那天的记录就直说没有，不要编。\n"
    ),
    parameters={
        "type": "object",
        "properties": {
            "date": {
                "type": "string",
                "description": "日期，例如 2026-11-28；留空表示最近一次更新。",
            }
        },
        "required": [],
    },
)
def _news_caption(record: dict[str, Any]) -> str:
    """速报图配的一句话：日期 + 每个分类的条数与武器系列。"""
    parts: list[str] = []
    series: set[str] = set()
    for section in record["sections"]:
        items = [item for item in section["items"] if item.get("id") is not None]
        if not items:
            continue
        series.update(
            item["category"]
            for item in items
            if item.get("category") and item["category"] != "普通"
        )
        parts.append(f"{section['title']} {len(items)}")
    tail = f"（{'、'.join(sorted(series))}）" if series else ""
    return f"{record['date']} 更新：{'、'.join(parts)}{tail}"


async def _render_news_card(record: dict[str, Any], config: Any) -> bytes | None:
    """把一天更新画成一张速报图；没有中文字体或渲染失败时返回 None。"""
    if not config.news_card or font_file() is None:
        return None
    thumbs: dict[tuple[str, int], bytes] = {}
    pair_count = 0
    for section in record["sections"]:
        for item in section["items"]:
            if (
                not item.get("resolved")
                or item.get("id") is None
                or pair_count >= _CARD_THUMB_LIMIT
            ):
                continue
            pair_count += 1
            kind = item["kind"]
            item_id = int(item["id"])
            image = await fetch_thumb(
                config, kind, item_id, 1 if kind == "character" else None
            )
            if image:
                thumbs[(kind, item_id)] = image
    try:
        return await anyio.to_thread.run_sync(render_news_card, record, thumbs)
    except Exception:
        logger.warning("更新速报渲染失败", exc_info=True)
        return None


async def gbf_news(date: str = "") -> str:
    """查询某一天的更新记录，返回事实清单并附带一张速报图（或缩略图）"""
    repo = await get_memory()
    if repo is None:
        return "GBF 数据库暂时不可用"
    pool = repo.pool
    day = normalize_date(date) if date.strip() else await latest_date(pool)
    if day is None:
        return "日期看不懂，请给出完整日期，例如 2026-11-28。"
    record, live = await get_news(pool, day)
    if record is None:
        return f"wiki 里没有 {day} 的更新记录（更新记录从 2019 年开始）。"
    config = get_gbf_config()
    card = await _render_news_card(record, config)
    if card is not None:
        queue_image(f"gbf-news-{day}.png", card)
        caption = _news_caption(record)
        if live:
            caption += "\n（这条是刚刚从 wiki 实时抓取的）"
        return caption
    text = describe(record)
    if live:
        text += "\n（这条是刚刚从 wiki 实时抓取的）"
    for kind, item_id in thumb_targets(record):
        image = await fetch_thumb(config, kind, item_id)
        if image:
            queue_image(f"gbf-{kind}-{item_id}.jpg", image)
    return text

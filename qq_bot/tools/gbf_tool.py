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
    item_thumb_target,
    latest_date,
    normalize_date,
    thumb_targets,
)
from qq_bot.gbf.news_card import font_file, render_news_card
from qq_bot.gbf.query import (
    fetch_character,
    fetch_item,
    find_candidates,
    find_character,
    find_item,
)
from qq_bot.gbf.team import build_team, find_alternatives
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
        items = section["items"]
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
            target = item_thumb_target(item)
            if target is None or pair_count >= _CARD_THUMB_LIMIT:
                continue
            pair_count += 1
            image = await fetch_thumb(
                config, target["kind"], target["id"], target.get("variant")
            )
            if image:
                thumbs[(item["kind"], int(item["id"]))] = image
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
    for target in thumb_targets(record):
        image = await fetch_thumb(
            config, target["kind"], target["id"], target.get("variant")
        )
        if image:
            queue_image(f"gbf-{target['kind']}-{target['id']}.jpg", image)
    return text


def format_candidates(
    rows: list[dict[str, Any]],
    *,
    element: str | None = None,
    roles: list[str] | None = None,
) -> str:
    """候选池排版：一行一个角色，带定位与标签。"""
    condition = []
    if element:
        condition.append(element)
    if roles:
        condition.append("/".join(roles))
    prefix = "、".join(condition)
    header = f"按「{prefix}」筛出 {len(rows)} 个 SSR 角色（数据来自 wiki）："
    lines = [header]
    for row in rows:
        roles_text = "/".join(row.get("roles") or []) or "定位未知"
        tags = [str(tag) for tag in (row.get("tags") or [])][:4]
        title = str(row.get("title_jp") or "").strip()
        line = f"- {row['name']}（{row.get('element') or ''} {row.get('rarity') or ''} · {roles_text}）"
        if title:
            line += f" {title}"
        if tags:
            line += f"\n  标签：{'、'.join(tags)}"
        lines.append(line)
    lines.append("\n需要某个的详细技能/数值，再用 gbf_lookup 按名字查。")
    return "\n".join(lines)


@register_tool(
    name="gbf_candidates",
    description=(
        "从《碧蓝幻想》(GBF) 的 SSR 角色里按属性 / 定位 / 标签筛出候选池，"
        "用于「水属输出有哪些」「光属奶妈推荐」这类纯选人问题。\n\n"
        "## 何时调用\n"
        "用户问某个属性/定位有哪些角色、要给队伍选人时调用。"
        "有具体副本或打法（FA/速刷/手操）时先用 gbf_boss 读机制，再用 search 查当前作业，"
        "不要用这个工具直接定队。"
        "只问某一个角色的资料时用 gbf_lookup，不要用这个工具。\n\n"
        "## 规则\n"
        "- 返回的是 wiki 结构化事实（定位与标签由技能文本归纳），不要添油加醋。\n"
        "- 结果可能很多，挑最贴合的几个人回答，不要全部罗列。\n"
        "- 拿不准定位就先只按属性筛，再逐步收窄。\n"
    ),
    parameters={
        "type": "object",
        "properties": {
            "element": {
                "type": "string",
                "enum": ["火", "水", "土", "风", "光", "暗"],
                "description": "可选：属性筛选，中文属性名。",
            },
            "roles": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": ["治疗", "坦克", "输出", "辅助", "弱体"],
                },
                "description": "可选：定位筛选，可多选。",
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "可选：技能标签筛选，例如「追击」「暴击」「回复」「奥义加速」。"
                    "标签由技能描述归纳，不确定时留空。"
                ),
            },
            "limit": {
                "type": "integer",
                "description": "最多返回多少个角色，默认 12，上限 30。",
            },
        },
        "required": [],
    },
)
async def gbf_candidates(
    element: str | None = None,
    roles: list[str] | None = None,
    tags: list[str] | None = None,
    limit: int = 12,
) -> str:
    """按属性/定位/标签筛 GBF SSR 角色，返回候选池清单"""
    repo = await get_memory()
    if repo is None:
        return "GBF 数据库暂时不可用"
    rows = await find_candidates(
        repo.pool,
        element=element,
        roles=roles,
        tags=tags,
        limit=max(1, min(int(limit or 12), 30)),
    )
    if not rows:
        return "按这些条件没有筛到角色，换个属性或定位再试。"
    return format_candidates(rows, element=element, roles=roles)


def format_team(result: dict[str, Any]) -> str:
    """配队结果排版：机制需求 → 主角 → 3 人 → 替补 → 假设。"""
    if result.get("mode") == "raid":
        return format_raid(result)
    element = result.get("element") or "通用"
    boss = result.get("boss") or {}
    head = f"【{element}队"
    if boss.get("title"):
        head += f" · 针对{boss['title']}"
    head += "】"
    lines = [head]
    if boss.get("required_tags"):
        lines.append(f"- 机制需求：{'、'.join(boss['required_tags'])}")
    job = result.get("job")
    if job:
        lines.append(f"- 主角：{job['name']}（{job.get('reason') or ''}）")
    for index, member in enumerate(result.get("members") or [], 1):
        roles = "/".join(member.get("roles") or []) or "定位未知"
        lines.append(
            f"{index}. {member['name']}（{member.get('element') or ''} {roles}）"
            f"— {member.get('reason') or ''}"
        )
    substitute = result.get("substitute")
    if substitute:
        lines.append(f"- 替补：{substitute['name']}（{substitute.get('reason') or ''}）")
    notes = result.get("assumptions") or []
    if notes:
        lines.append("说明：" + " ".join(notes))
    return "\n".join(lines)


def format_raid(result: dict[str, Any]) -> str:  # noqa: C901, PLR0912, PLR0915
    """副本攻略排版：机制 → 各打法 → 角色/职业 → 轴与注意。"""
    raid = result.get("raid") or {}
    head = f"【{raid.get('title') or '副本'}"
    aliases = raid.get("aliases") or []
    if aliases:
        head += f"（{aliases[0]}）"
    if raid.get("difficulty"):
        head += f"·{raid['difficulty']}"
    head += "】"
    lines = [head]

    meta = []
    meta.append(f"{raid['element']}属性" if raid.get("element") else "无属性")
    if raid.get("level"):
        meta.append(f"Lv{raid['level']}")
    if raid.get("party_size"):
        meta.append(f"{raid['party_size']}人")
    if raid.get("hp"):
        meta.append(f"HP {raid['hp']}")
    if meta:
        lines.append("- " + " / ".join(str(item) for item in meta))
    if raid.get("weak_resist"):
        lines.append(f"- 弱体耐性：{'、'.join(raid['weak_resist'][:6])}")

    mechanics = raid.get("mechanics") or []
    if mechanics:
        lines.append("- 关键机制：")
        lines.extend(f"  - {item}" for item in mechanics)
    if raid.get("counter"):
        lines.append(f"- 通常属性：{raid['counter']}（克制 {raid.get('element')}）")

    for play in result.get("plays") or []:
        tags = "/".join(play.get("tags") or [])
        lines.append(f"## 打法：{play['name']}" + (f"（{tags}）" if tags else ""))
        if play.get("summary"):
            lines.append(f"- 思路：{play['summary']}")
        variants = play.get("variants") or []
        if variants:
            for variant in variants:
                label = f"- 编成：{variant['name']}"
                if variant.get("job"):
                    label += f"（{variant['job']}）"
                lines.append(label)
                if variant.get("note"):
                    lines.append(f"  - 说明：{variant['note']}")
                if variant.get("members"):
                    lines.append(
                        "  - 前排："
                        + "、".join(_member_line(item) for item in variant["members"])
                    )
                if variant.get("backline"):
                    lines.append(
                        "  - 后排："
                        + "、".join(_member_line(item) for item in variant["backline"])
                    )
                lines.extend(
                    f"  - 调整：{warning}" for warning in variant.get("warnings") or []
                )
        else:
            job = play.get("job") or ""
            if job:
                note = f" — {play['job_note']}" if play.get("job_note") else ""
                lines.append(f"- 主角：{job}{note}")
            members = play.get("members") or []
            if members:
                lines.append("- 前排：")
                for index, member in enumerate(members, 1):
                    lines.append(f"  {index}. {_member_line(member)}")
            backline = play.get("backline") or []
            if backline:
                lines.append(
                    "- 后排：" + "、".join(_member_line(item) for item in backline)
                )
            lines.extend(
                f"- 调整：{warning}" for warning in play.get("warnings") or []
            )
        if play.get("rotation"):
            lines.append("- 轴：" + "".join(play["rotation"]))
        if play.get("checks"):
            lines.append("- 注意：" + "".join(play["checks"]))
        if play.get("tips"):
            lines.append("- 提示：" + "".join(play["tips"]))

    extra = result.get("extra") or []
    if extra:
        lines.append("- 额外要求：" + "、".join(str(item.get("name") or "") for item in extra))
    notes = result.get("assumptions") or []
    if notes:
        lines.append("说明：" + " ".join(notes))
    return "\n".join(lines)


def _member_line(member: dict[str, Any]) -> str:
    """角色一行：名字（属性/定位）— 攻略理由。"""
    element = member.get("element") or ""
    roles = "/".join(member.get("roles") or [])
    detail = "/".join(item for item in (element, roles) if item)
    line = f"{member.get('name') or ''}"
    if detail:
        line += f"（{detail}）"
    if member.get("why"):
        line += f" — {member['why']}"
    return line


def format_alternatives(result: dict[str, Any]) -> str:
    """下位替代排版：替代者 + 保留能力 + 损失。"""
    target = result.get("target")
    if not target:
        return "wiki 数据里没有找到这个角色。"
    lines = [f"「{target.get('name') or ''}」的替代："]
    if result.get("source"):
        lines.append(f"（按攻略库：{result['source']}）")
    alternatives = result.get("alternatives") or []
    if not alternatives:
        if result.get("note"):
            lines.append(f"- {result['note']}")
        else:
            lines.append("- 同属性下没有找到更合适的替代。")
    for item in alternatives:
        roles = "/".join(item.get("roles") or [])
        detail = " ".join(
            value for value in (item.get("element") or "", roles) if value
        )
        line = f"- {item['name']}"
        if detail:
            line += f"（{detail}）"
        line += f"：{item.get('reason') or ''}"
        lines.append(line)
    if result.get("note") and alternatives:
        lines.append(f"- {result['note']}")
    return "\n".join(lines)


@register_tool(
    name="gbf_team",
    description=(
        "按《碧蓝幻想》(GBF) 的副本与打法（FA / 速刷 / 手操）给出配队模板，"
        "或按角色定位、技能标签、Boss 机制组一套通用阵容。\n\n"
        "## 何时调用\n"
        "用户问「老七怎么配队」「水3.0 FA 带谁」「极巴怎么打」「打光龙HL带谁」"
        "这类配队、选人、副本打法问题时调用。\n"
        "只问某一个角色的资料时用 gbf_lookup，不要用这个工具。\n\n"
        "## 规则\n"
        "- 先识别副本和打法：副本名传 boss（支持「老七」「水3.0」「极巴」「无限」「齐格飞」「科斯莫拉」「阿加斯提亚」「迪亚斯珀拉」等），"
        "打法传 playstyle（FA / 速刷 / 蓝箱线 / 1T / 3T / 残业 / 奥义轴 / 通常轴 / 技伤轴 / 混伤轴 / 减速轴 / 自发 / 救援 / 手操 / 跑T / solo / 开荒）。\n"
        "- 有攻略库的副本会返回机制、各打法模板、主角职业、前排/后排与下位替代；"
        "没有攻略库的副本退回通用机制推荐。\n"
        "- 用户说没有某个角色，把名字放进 exclude；要求必须带谁，放进 must_include。\n"
        "- 不要把模板说成强度榜；回答时说明按全图鉴推荐、不含武器盘/召唤石。\n"
        "- 只讲这套为什么这么配、机制怎么应对，不要罗列候选池。\n"
    ),
    parameters={
        "type": "object",
        "properties": {
            "element": {
                "type": "string",
                "enum": ["火", "水", "土", "风", "光", "暗"],
                "description": "可选：队伍属性，中文属性名；有副本时通常留空。",
            },
            "boss": {
                "type": "string",
                "description": (
                    "可选：Boss 名或黑话，例如「老七」「水3.0」「极巴」「光龙HL」；"
                    "留空表示泛用队。"
                ),
            },
            "playstyle": {
                "type": "string",
                "description": (
                    "可选：打法，例如 FA、速刷/周回、蓝箱线、1T/3T 到线、残业、"
                    "奥义轴、通常轴、技伤轴、混伤轴、减速轴、自发、救援、"
                    "手操、跑T、solo、开荒。"
                    "用户没提打法时留空，工具会列出所有打法。"
                ),
            },
            "roles": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": ["治疗", "坦克", "输出", "辅助", "弱体"],
                },
                "description": "可选：用户明确要求的定位。",
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选：用户明确要求的能力，例如「回复」「净化」「驱散」。",
            },
            "exclude": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选：用户没有或不想用的角色名。",
            },
            "must_include": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选：必须上场的角色名。",
            },
        },
        "required": [],
    },
)
async def gbf_team(  # noqa: PLR0913, PLR0917 - 工具参数彼此正交
    element: str | None = None,
    boss: str | None = None,
    playstyle: str | None = None,
    roles: list[str] | None = None,
    tags: list[str] | None = None,
    exclude: list[str] | None = None,
    must_include: list[str] | None = None,
) -> str:
    """按副本 + 打法或属性/约束组一套阵容，返回机制、职业、角色与理由"""
    repo = await get_memory()
    if repo is None:
        return "GBF 数据库暂时不可用"
    result = await build_team(
        repo.pool,
        element=element,
        boss=boss,
        playstyle=playstyle,
        roles=roles,
        tags=tags,
        exclude=exclude,
        must_include=must_include,
    )
    if result.get("mode") == "raid":
        return format_raid(result)
    if not result["members"]:
        return "按这些条件没有凑出可用阵容，换个属性或放宽限制再试。"
    return format_team(result)


@register_tool(
    name="gbf_alternatives",
    description=(
        "给《碧蓝幻想》(GBF) 的指定角色找功能相近的下位替代。\n\n"
        "## 何时调用\n"
        "用户说「我没有XX」「XX换谁」「XX有什么替代」时调用。\n\n"
        "## 规则\n"
        "- 若角色是副本攻略库里的核心（老七/水3.0/极巴），优先返回攻略库给出的下位替代；"
        "没有替代时会直接说明。\n"
        "- 其余角色返回同属性下定位/标签最接近的 2-3 人，并说明保留了什么、缺了什么。\n"
        "- 这是功能替代，不是强度排序，不要说谁更强。\n"
        "- 用户还提到别的没有的角色，放进 exclude。\n"
    ),
    parameters={
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "要替代的角色名，例如「莉莉」。",
            },
            "element": {
                "type": "string",
                "enum": ["火", "水", "土", "风", "光", "暗"],
                "description": "可选：限定属性；留空沿用目标角色的属性。",
            },
            "roles": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": ["治疗", "坦克", "输出", "辅助", "弱体"],
                },
                "description": "可选：必须保留的定位。",
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选：必须保留的能力标签。",
            },
            "exclude": {
                "type": "array",
                "items": {"type": "string"},
                "description": "可选：其他不可用的角色名。",
            },
            "limit": {
                "type": "integer",
                "description": "返回几个替代，默认 3，上限 10。",
            },
        },
        "required": ["name"],
    },
)
async def gbf_alternatives(  # noqa: PLR0913, PLR0917 - 工具参数彼此正交
    name: str,
    element: str | None = None,
    roles: list[str] | None = None,
    tags: list[str] | None = None,
    exclude: list[str] | None = None,
    limit: int = 3,
) -> str:
    """给指定角色找功能相近的下位替代"""
    repo = await get_memory()
    if repo is None:
        return "GBF 数据库暂时不可用"
    result = await find_alternatives(
        repo.pool,
        name,
        element=element,
        roles=roles,
        tags=tags,
        exclude=exclude,
        limit=max(1, min(int(limit or 3), 10)),
    )
    return format_alternatives(result)

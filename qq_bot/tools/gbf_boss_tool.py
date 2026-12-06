# ruff: noqa: E501   # 工具说明含中文长句
"""`gbf_boss`：现场读取副本的机制、特动与 wiki 攻略原文。

工具只提供事实材料，不给配队结论；配队/打法由子 agent 结合 NGA 检索
与角色技能自己归纳。
"""

from __future__ import annotations

from typing import Any

from huijiwiki.client import WikiError

from qq_bot.gbf.names import resolve_raid_title
from qq_bot.gbf.query import fetch_boss, find_boss
from qq_bot.gbf.wiki import WikiSection, clean_text, fetch_sections, page_url
from qq_bot.services.memory_writing import get_memory

from .registry import register_tool

_TEXT_LIMIT = 9000
_SECTION_LIMIT = 3000
_ACTION_LIMIT = 40
_STRATEGY_KEYS = ("攻略", "机制", "配队", "编成", "基础信息")


def _clip(text: str, limit: int) -> str:
    flat = text.strip()
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def _format_actions(actions: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for action in actions[:_ACTION_LIMIT]:
        name = action.get("name_chs") or action.get("name_jp") or "未命名特动"
        trigger = action.get("trigger") or action.get("phase") or ""
        prefix = f"[{trigger}] " if trigger else ""
        body = _clip(clean_text(str(action.get("body") or "")), 400)
        lines.append(f"- {prefix}{name}：{body}" if body else f"- {prefix}{name}")
    if len(actions) > _ACTION_LIMIT:
        lines.append(f"- （还有 {len(actions) - _ACTION_LIMIT} 条特动未展开）")
    return lines


def _pick_sections(sections: tuple[WikiSection, ...]) -> list[WikiSection]:
    picked = [
        section
        for section in sections
        if any(key in section.title for key in _STRATEGY_KEYS)
    ]
    return picked or [section for section in sections if section.text]


def _format_meta(row: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    meta: list[str] = []
    if row.get("element"):
        meta.append(f"{row['element']}属性")
    if row.get("level"):
        meta.append(f"Lv{row['level']}")
    if row.get("party_size"):
        meta.append(f"{row['party_size']}人")
    if row.get("hp"):
        meta.append(f"HP {row['hp']}")
    if row.get("rank"):
        meta.append(f"Rank {row['rank']}")
    if meta:
        lines.append("- " + " / ".join(str(item) for item in meta))
    if row.get("weak_resist"):
        lines.append(
            "- 弱体耐性：" + "、".join(str(item) for item in row["weak_resist"][:8])
        )
    if row.get("preamble"):
        lines.append(f"- 副本说明：{_clip(clean_text(str(row['preamble'])), 800)}")
    return lines


def _format_wiki_sections(sections: tuple[WikiSection, ...]) -> list[str]:
    lines: list[str] = []
    used = 0
    for section in _pick_sections(sections):
        if used >= _TEXT_LIMIT:
            break
        body = _clip(section.text, min(_SECTION_LIMIT, _TEXT_LIMIT - used))
        if not body:
            continue
        heading = "#" * min(section.level, 4)
        lines.append(f"{heading} {section.title}")
        lines.append(body)
        used += len(body)
    return lines


def format_boss(
    *,
    title: str,
    boss: dict[str, Any] | None,
    sections: tuple[WikiSection, ...],
) -> str:
    """把数据库机制与 wiki 攻略原文拼成给模型阅读的材料。"""
    row = boss or {}
    lines = [f"【{title} · wiki 原文】", *_format_meta(row)]

    actions = row.get("actions") or []
    if actions:
        lines.append("## 特动 / 机制（wiki Boss 页）")
        lines.extend(_format_actions(actions))

    lines.append("## 攻略原文（来自 wiki，可能有过期内容，注意页面更新日期）")
    lines.extend(_format_wiki_sections(sections))
    lines.append(f"来源：{page_url(title)}")
    return "\n".join(lines)


@register_tool(
    name="gbf_boss",
    description=(
        "读取《碧蓝幻想》(GBF) 某个副本的 wiki 机制、特动和攻略原文（含配队/轴）。\n\n"
        "## 何时调用\n"
        "用户问副本怎么打、怎么配队、某个打法（FA/1T/3T/蓝箱/残业/手操）时，"
        "先调用它拿机制与 wiki 攻略原文；1T/3T/蓝箱等 wiki 没写的轴，再配合 `search` 查 NGA。\n\n"
        "## 规则\n"
        "- 返回的是 wiki 原文和结构化特动，不是最终答案；必须自己对照角色技能、"
        "当前环境与用户约束后归纳，不要把整段原文直接复述给用户。\n"
        "- 原文可能过期：注意段落里的更新日期，并用 `search` 交叉核对最新作业。\n"
        "- 认不出副本或 wiki 没有该页时直说，不要编机制。\n"
        "- 只用来查副本；查角色/武器/召唤石用 `gbf_lookup`，查更新用 `gbf_news`。\n"
    ),
    parameters={
        "type": "object",
        "properties": {
            "boss": {
                "type": "string",
                "description": (
                    "副本名或黑话，例如「老七」「希耶提HL」「水3.0」「极巴」"
                    "「无限」「齐格飞」「科斯莫拉」「阿加斯提亚」「迪亚斯珀拉」。"
                ),
            }
        },
        "required": ["boss"],
    },
)
async def gbf_boss(boss: str) -> str:
    """读取副本机制、特动与 wiki 攻略原文"""
    name = (boss or "").strip()
    if not name:
        return "请提供副本名，例如「老七」「水3.0」「极巴」。"
    title = resolve_raid_title(name) or name
    repo = await get_memory()
    if repo is None:
        return "GBF 数据库暂时不可用"
    pool = repo.pool

    row: dict[str, Any] | None = None
    rows = await find_boss(pool, title)
    if not rows:
        rows = await find_boss(pool, name)
    if rows:
        title = str(rows[0].get("title") or title)
        row = await fetch_boss(pool, str(rows[0]["boss_key"]))

    try:
        sections = await fetch_sections(title)
    except WikiError:
        if row is None:
            return f"wiki 里没有找到副本「{name}」的页面，也没有对应的 Boss 数据。"
        sections = ()

    if row is None and not sections:
        return f"wiki 里没有找到副本「{name}」的页面。"
    return format_boss(
        title=title,
        boss=row,
        sections=sections,
    )

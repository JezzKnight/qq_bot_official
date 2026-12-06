"""解析灰机 wiki 的主角职业页：``{{职业信息}}`` + ``{{主角技能}}``。

职业页标题就是职业中文名（如 ``剑圣``），页面分 ``==技能==`` 与 ``==Limit技能==``
两段，各自用 ``{{主角技能|…}}`` 列技能。
"""

from __future__ import annotations

import re
from typing import Any

from huijiwiki.feeds.boss import flatten, split_templates, template_params

_HEADING = re.compile(r"^==+\s*([^=]+?)\s*==+\s*$", re.MULTILINE)
_SKILL = re.compile(r"\{\{\s*主角技能\s*\|")


def _skill_blocks(text: str) -> list[tuple[str, str]]:
    """返回 ``[(所属小节, 模板块)]``；排除 ``{{主角技能|s}}`` / ``|e`` 这类占位。"""
    headings = [(m.start(), m.group(1)) for m in _HEADING.finditer(text)]
    blocks: list[tuple[str, str]] = []
    index = 0
    while True:
        match = _SKILL.search(text, index)
        if match is None:
            break
        depth = 0
        cursor = match.start()
        while cursor < len(text) - 1:
            pair = text[cursor : cursor + 2]
            if pair == "{{":
                depth += 1
                cursor += 2
                continue
            if pair == "}}":
                depth -= 1
                cursor += 2
                if depth == 0:
                    break
                continue
            cursor += 1
        block = text[match.start() : cursor]
        index = cursor
        section = next(
            (name for start, name in reversed(headings) if start < match.start()),
            "",
        )
        if re.match(r"\{\{\s*主角技能\s*\|\s*[se]\s*\}\}", block):
            continue
        blocks.append((section, block))
    return blocks


def parse_job_page(text: str) -> dict[str, Any]:
    """职业页 → ``{"info": {...}, "skills": [...]}``。"""
    info_block = split_templates(text, "职业信息")
    info = template_params(info_block[0]) if info_block else {}
    skills: list[dict[str, Any]] = []
    for section, block in _skill_blocks(text):
        params = template_params(block)
        kind = "limit" if "Limit" in section else "normal"
        skills.append(
            {
                "sort": len(skills),
                "kind": kind,
                "section": section,
                "name": flatten(params.get("name", "")),
                "name_chs": flatten(params.get("name_chs", "")),
                "icon": params.get("icon", "").strip(),
                "cd": flatten(params.get("cd", "")),
                "desc": flatten(params.get("desc", "")),
                "learn": params.get("learn", "").strip(),
                "category": params.get("category", "").strip(),
            }
        )
    return {
        "jp_cost": flatten(info.get("所需JP", "")),
        "desc_chs": flatten(info.get("说明中文", "")),
        "desc_jp": flatten(info.get("说明日文", "")),
        "base_da": flatten(info.get("基础DA", "")),
        "base_ta": flatten(info.get("基础TA", "")),
        "weapon_id": info.get("职业武器", "").strip(),
        "mastery": flatten(info.get("精通奖励", "")),
        "level_total": flatten(info.get("级别奖励总计", "")),
        "support": flatten(info.get("应援效果", "")),
        "info": {key: flatten(value) for key, value in info.items()},
        "skills": skills,
    }

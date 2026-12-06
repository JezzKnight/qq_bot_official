"""解析灰机 wiki 的 Boss 页：``{{BOSS信息}}`` 与 ``{{特动表}}``。

目标不是还原全部修饰，而是抽出「机制」需要的字段：属性、HP、防御、CT、
弱体耐性、以及每个特动的名称 / 阶段 / 效果文本。

特动表有几种写法，实测都见过：

* 参数式：``|满豆1={{预兆|特动中文=岛投掷|效果=…}}``、``|特动3=…``；
* 表格式：``|-`` 行里嵌 ``{{特动|光炎}}`` 后跟效果文字；
* 正文式：直接写 ``{{特动|…}}``。

因此按「参数值里出现的特动模板」定位，再按 ``----`` / ``|-`` 切分。
"""

from __future__ import annotations

import re
from typing import Any

_PHASE = re.compile(r"\{\{\s*c\s*\|\s*([^}]+?)\s*\}\}")
_INLINE = re.compile(
    r"\{\{\s*(s|cb|item|c|N|OD|Boss|label)\s*\|\s*([^|}]*)\s*(?:\|[^}]*)?\}\}"
)
_BOSS_HEAD = re.compile(r"\{\{\s*Boss\s*\|\s*(\d+)\s*\|\s*([^|}]+)")
_TRIGGER = re.compile(r"\{\{\s*特动\s*\|\s*([^|}]*)\s*(?:\|\s*([^}|]*))?")
_TRIGGER_NAME = re.compile(
    r"\{\{\s*特动\s*\|\s*([^|}]*)\s*(?:\|\s*([^}|]*))?\}\}"
)
_BR = re.compile(r"<br\s*/?>")
_LINK = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]+)\]\]")
_TABLE_LINE = re.compile(r"^(?:\|-?|[|!}])\s*$")
_SEGMENT = re.compile(r"^\s*(?:-{4,}|\|-+)\s*$", re.MULTILINE)


def _strip_outer(text: str) -> str:
    """去掉最外层的 ``{{`` / ``}}``。"""
    body = text.strip()
    if body.startswith("{{"):
        body = body.removeprefix("{{")
    if body.endswith("}}"):
        body = body.removesuffix("}}")
    return body


def split_templates(text: str, name: str) -> list[str]:
    """取出所有 ``{{name|...}}`` 的完整块（支持嵌套与跨行）。"""
    blocks: list[str] = []
    index = 0
    pattern = re.compile(r"\{\{\s*" + re.escape(name) + r"\s*[|}\n]")
    while True:
        match = pattern.search(text, index)
        if match is None:
            break
        start = match.start()
        depth = 0
        cursor = start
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
        blocks.append(text[start:cursor])
        index = cursor
    return blocks


def template_params(block: str) -> dict[str, str]:
    """把模板块拆成参数表；``|`` 只在顶层分割，嵌套模板原样保留。"""
    body = _strip_outer(block)
    parts: list[str] = []
    depth = 0
    link_depth = 0
    current: list[str] = []
    previous = ""
    for char in body:
        if char == "[" and previous == "[":
            link_depth += 1
        elif char == "]" and previous == "]" and link_depth:
            link_depth -= 1
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        if char == "|" and depth == 0 and link_depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(char)
        previous = char
    parts.append("".join(current))
    params: dict[str, str] = {}
    for part in parts[1:]:
        if "=" not in part:
            continue
        key, _, value = part.partition("=")
        params[key.strip()] = value.strip()
    return params


_RESIDUAL = re.compile(r"\{\{[^{}]*\}\}")
_TRIGGER_TOKEN = re.compile(r"\{\{\s*(N|OD)\s*(?:\|[^}]*)?\}\}")


def _strip_residual(text: str) -> str:
    """反复去掉残余模板，直到没有可匹配的内层模板。"""
    while "{{" in text:
        stripped = _RESIDUAL.sub("", text)
        if stripped == text:
            break
        text = stripped
    return text


def _inline(text: str) -> str:
    text = _TRIGGER_NAME.sub(lambda m: m.group(1).strip(), text)
    text = _INLINE.sub(lambda m: m.group(2).strip(), text)
    text = _PHASE.sub(lambda m: f"[{m.group(1)}]", text)
    text = _LINK.sub(lambda m: m.group(1), text)
    return _strip_residual(text)


def flatten(value: str) -> str:
    """把内联模板压成纯文本，保留阶段标记。"""
    return _BR.sub("\n", _inline(value)).replace("'''", "").strip()


def _weak_resist(value: str) -> list[str]:
    names = re.findall(r"\{\{\s*s\s*\|\s*([^|}]+)", value)
    return [name.strip() for name in names if name.strip()]


def _clean_body(segment: str) -> str:
    """清掉表格语法与内联模板，保留阶段标记。"""
    text = _BR.sub("\n", _inline(segment)).replace("'''", "")
    lines: list[str] = []
    for raw_line in text.splitlines():
        stripped = raw_line.strip()
        if not stripped or _TABLE_LINE.fullmatch(stripped):
            continue
        line = re.sub(r"^[|!]+\s*", "", stripped)
        if line:
            lines.append(line)
    text = "\n".join(lines)
    text = re.sub(r"[&|]+\s*$", "", text)
    return re.sub(r"\n{3,}", "\n", text).strip()


def _segment_action(
    part: str, index: int, phase: str, trigger: str = ""
) -> dict[str, Any] | None:
    """从一个 ``----`` / ``|-`` 片段里取出名称与效果。"""
    name = ""
    body = ""
    prem_blocks = split_templates(part, "预兆")
    if prem_blocks:
        params = template_params(prem_blocks[0])
        name = flatten(params.get("特动中文", ""))
        body = flatten(params.get("效果", ""))
    if not name:
        trig = _TRIGGER.search(part)
        if trig:
            name = trig.group(1).strip()
    if "{|" in part or "rowspan" in part or "class=" in part:
        return None
    cleaned = _clean_body(part)
    if not name:
        lines = [line for line in cleaned.splitlines() if line]
        if not lines:
            return None
        name = lines[0]
    phase_match = _PHASE.search(part)
    if not trigger:
        trigger = "/".join(dict.fromkeys(_TRIGGER_TOKEN.findall(part)))
    return {
        "sort": index,
        "phase": phase_match.group(1).strip() if phase_match else phase,
        "trigger": trigger,
        "name_chs": name,
        "name_jp": "",
        "body": body or cleaned,
    }


def _param_actions(trigger: dict[str, str]) -> list[dict[str, Any]]:
    """参数式特动表：``满豆1`` / ``特动3`` / ``特殊行动`` 的值里放动作。"""
    actions: list[dict[str, Any]] = []
    for key, value in trigger.items():
        if not (key.startswith(("满豆", "特动", "特殊行动")) or "{{预兆" in value):
            continue
        for part in _SEGMENT.split(value):
            action = _segment_action(part, len(actions), "", key)
            if action is not None:
                actions.append(action)
    return actions


def _actions(trigger: dict[str, str], raw: str) -> list[dict[str, Any]]:
    """把特动表拆成动作列表；兼容参数式、表格式与正文式。"""
    actions = _param_actions(trigger)
    if not actions:
        actions = [
            action
            for part in _SEGMENT.split(raw)
            if (
                "{{特动" in part or "{{预兆" in part
            ) and (action := _segment_action(part, len(actions), "")) is not None
        ]
    unique: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for action in actions:
        key = (action["name_chs"], action["body"])
        if key in seen:
            continue
        seen.add(key)
        action["sort"] = len(unique)
        unique.append(action)
    return unique


def parse_boss_page(text: str) -> dict[str, Any]:
    """Boss 页 wikitext → ``{"info": {...}, "actions": [...]}``。"""
    info_block = split_templates(text, "BOSS信息")
    trigger_block = split_templates(text, "特动表")
    info = template_params(info_block[0]) if info_block else {}
    trigger = template_params(trigger_block[0]) if trigger_block else {}
    head = _BOSS_HEAD.search(trigger.get("头", ""))
    element = flatten(info.get("属性颜色", "")).replace("属性", "")
    return {
        "element": element,
        "level": flatten(info.get("等级", "")),
        "hp": flatten(trigger.get("HP", "")),
        "defense": flatten(trigger.get("防", "")),
        "ct": flatten(trigger.get("CT", "")),
        "weak_resist": _weak_resist(trigger.get("弱耐", "")),
        "preamble": flatten(trigger.get("前说明", "")),
        "ticket": flatten(info.get("门票", "")),
        "party_size": flatten(info.get("参战人数", "")),
        "rank": flatten(info.get("Rank", "")),
        "drops": flatten(info.get("主要掉落", "")),
        "boss_id": int(head.group(1)) if head else 0,
        "boss_name": head.group(2).strip() if head else "",
        "info": {key: flatten(value) for key, value in info.items()},
        "actions": _actions(trigger, text),
    }

"""把角色技能文本抽成配队画像：定位（roles）与能力标签（tags）。

规则是「词典 + 正则」，不做语义理解：命中即计数。好处是可解释、可增量维护，
坏处是只认中文描述里的常见说法，生僻机制要补词条。
"""

from __future__ import annotations

import re
from typing import Any

#: 标签 → 正则（对中文技能描述匹配，忽略大小写）
TAG_RULES: tuple[tuple[str, str], ...] = (
    ("回复", r"回复|治疗|再生"),
    ("净化", r"净化|解除.{0,6}弱体|弱体效果.{0,4}解除"),
    ("预防盾", r"预防盾|预防.{0,4}伤害|挡下"),
    ("护盾", r"护盾|屏障"),
    ("减伤", r"伤害减免|减伤|受到伤害.{0,6}减少"),
    ("嘲讽", r"嘲讽|挑衅|吸引.{0,4}攻击"),
    ("无敌", r"无敌|不会受到伤害"),
    ("回避", r"回避|闪避"),
    ("反击", r"反击"),
    ("即死回避", r"即死回避"),
    ("追击", r"追击"),
    ("连击", r"连击|二连|三连"),
    ("必TA", r"必定三连|必定TA|必定.{0,2}三连"),
    ("暴击", r"暴击|会心"),
    ("攻刃", r"攻击力UP|攻击力大幅UP|攻刃"),
    ("背水", r"背水"),
    ("浑身", r"浑身"),
    ("神威", r"神威"),
    ("属攻", r"[火水风土光暗]属性攻击UP|属性攻击UP"),
    ("属耐", r"[火水风土光暗]属性耐性|属性耐性UP|耐性UP"),
    ("弱体耐性", r"弱体耐性"),
    ("破防", r"防御力DOWN|防御力大幅DOWN|破甲"),
    ("弱体赋予", r"攻击力DOWN|中毒|灼烧|麻痹|睡眠|魅惑|恐怖|黑暗|命中率DOWN"),
    ("驱散", r"驱散|强化效果.{0,6}消除|消除.{0,4}强化"),
    ("奥义加速", r"奥义值.{0,6}(增加|UP|提升|获得量)"),
    ("奥义伤害", r"奥义伤害UP|奥义伤害.{0,4}提升"),
    ("奥义上限", r"奥义伤害上限UP|奥义上限UP"),
    ("奥义连锁", r"奥义连锁|连锁"),
    ("二动", r"二动|再次行动|二回行动"),
    ("消耗HP", r"消耗HP|HP消耗|消耗.{0,6}最大HP"),
    ("吸血", r"吸血"),
    ("复活", r"复活"),
    ("上限UP", r"上限UP|伤害上限UP"),
    ("技能封印", r"技能封印"),
    ("弱体免疫", r"弱体无效|弱体免疫"),
    ("行动不能", r"行动不能"),
)

_COMPILED = tuple(
    (tag, re.compile(pattern, re.IGNORECASE)) for tag, pattern in TAG_RULES
)

#: 命中词后的否定/削弱语境，紧跟才算（「回复不可」「攻击力DOWN无效」）
_NEG_SUFFIX = re.compile(r"^(?:不可|无效|不能|无法|封印|降低|DOWN|下降|减少|衰减)")
#: 命中词前的否定前缀（「无法回复」）
_NEG_PREFIX = re.compile(r"(?:无法|不能|不会|免疫|无效)$")

#: 定位规则：(定位, 证据标签, 最低总分, 必须有, 单项即可)
#: 「必须有」用于治疗（只有净化不算奶），「单项即可」用于嘲讽/破防这类强特征。
_ROLE_RULES: tuple[
    tuple[str, frozenset[str], int, frozenset[str], frozenset[str]], ...
] = (
    ("治疗", frozenset({"回复", "净化"}), 1, frozenset({"回复"}), frozenset()),
    (
        "坦克",
        frozenset({"嘲讽", "无敌", "护盾", "减伤", "回避", "预防盾"}),
        2,
        frozenset(),
        frozenset({"嘲讽"}),
    ),
    (
        "辅助",
        frozenset(
            {
                "攻刃",
                "属攻",
                "连击",
                "奥义加速",
                "预防盾",
                "属耐",
                "弱体耐性",
                "护盾",
            }
        ),
        2,
        frozenset(),
        frozenset(),
    ),
    (
        "弱体",
        frozenset({"破防", "弱体赋予", "驱散"}),
        2,
        frozenset(),
        frozenset({"破防", "弱体赋予"}),
    ),
    (
        "输出",
        frozenset(
            {"奥义伤害", "奥义上限", "追击", "暴击", "背水", "浑身", "神威", "上限UP"}
        ),
        2,
        frozenset(),
        frozenset(),
    ),
)

#: 一个角色最多保留几个定位，防止「五个定位全中」
_MAX_ROLES = 3
_ROLE_ORDER = tuple(role for role, *_ in _ROLE_RULES)


def _is_negated(text: str, start: int, end: int, tag: str) -> bool:
    """命中位置是否处在否定/削弱语境里。"""
    prefix = text[max(0, start - 4) : start]
    suffix = text[end : end + 6]
    if tag == "回复" and (
        prefix.endswith("被") or suffix.startswith(("上限", "力"))
    ):
        return True
    if _NEG_SUFFIX.match(suffix):
        return True
    return bool(_NEG_PREFIX.search(prefix))


def _text_has_hit(text: str, pattern: re.Pattern[str], tag: str) -> bool:
    """文本里是否存在至少一个未被否定的标签命中。"""
    return any(
        not _is_negated(text, match.start(), match.end(), tag)
        for match in pattern.finditer(text)
    )


def _texts(abilities: dict[str, list[dict[str, Any]]]) -> list[str]:
    """把奥义/技能/被动的名称与描述摊平成一串文本。"""
    parts: list[str] = []
    for entries in abilities.values():
        for entry in entries:
            parts.append(str(entry.get("name_chs") or ""))
            parts.append(str(entry.get("name_jp") or ""))
            parts.append(str(entry.get("desc") or ""))
    return parts


def build_profile(abilities: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """返回 ``{"roles": [...], "tags": [...], "tag_counts": {...}}``。"""
    texts = _texts(abilities)
    counts: dict[str, int] = {}
    for tag, pattern in _COMPILED:
        hits = sum(1 for text in texts if _text_has_hit(text, pattern, tag))
        if hits:
            counts[tag] = hits
    tags = sorted(counts, key=lambda tag: (-counts[tag], tag))
    scored: list[tuple[int, int, str]] = []
    for order, (role, evidence, min_score, must_have, single) in enumerate(
        _ROLE_RULES
    ):
        if not all(tag in counts for tag in must_have):
            continue
        score = sum(counts.get(tag, 0) for tag in evidence)
        if score < min_score and not any(tag in counts for tag in single):
            continue
        scored.append((score, order, role))
    scored.sort(key=lambda item: (-item[0], item[1]))
    selected = {role for _, _, role in scored[:_MAX_ROLES]}
    roles = [role for role in _ROLE_ORDER if role in selected]
    return {"roles": roles, "tags": tags, "tag_counts": counts}



def apply_profile(record: dict[str, Any]) -> dict[str, Any]:
    """给一条角色记录补上画像字段（原地修改并返回）。"""
    abilities = record.get("abilities") or {}
    if not isinstance(abilities, dict):
        abilities = {}
    profile = build_profile(abilities)  # type: ignore[arg-type]
    record["roles"] = profile["roles"]
    record["tags"] = profile["tags"]
    record["tag_counts"] = profile["tag_counts"]
    return record

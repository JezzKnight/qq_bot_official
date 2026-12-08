"""GBF 配队推荐：从角色画像、Boss 机制与职业应援里凑一套可解释的阵容。

不计算武器盘/召唤石收益；推荐基于 wiki 结构化事实（定位、标签、特动），
没有真实强度数据，所以「下位替代」是功能相似度，不是强度排序。
"""

from __future__ import annotations

import json
from collections import Counter
from typing import TYPE_CHECKING, Any

from qq_bot.gbf.playbooks import find_member_substitutes, find_raid
from qq_bot.gbf.query import (
    fetch_boss,
    find_boss,
    find_candidates,
    find_character,
)
from qq_bot.gbf.raid import build_raid_team

if TYPE_CHECKING:
    import asyncpg

_COUNTERS = {"火": "水", "水": "土", "土": "风", "风": "火", "光": "暗", "暗": "光"}
_ROLE_WEIGHTS = {"治疗": 1.2, "坦克": 1.0, "辅助": 1.1, "弱体": 0.9, "输出": 1.3}
_CORE_NEEDS = ("治疗", "辅助", "输出")
_MAX_MEMBERS = 3
_MAX_SAME_ROLE = 2

#: Boss 特动文本 → 队伍需要的能力标签
_BOSS_TAG_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("麻痹", ("净化", "预防盾", "弱体免疫")),
    ("睡眠", ("净化", "预防盾", "弱体免疫")),
    ("魅惑", ("净化", "预防盾", "弱体免疫")),
    ("恐怖", ("净化", "预防盾", "弱体免疫")),
    ("黑暗", ("净化", "预防盾", "弱体免疫")),
    ("亡灵化", ("净化", "预防盾")),
    ("攻击力down", ("净化",)),
    ("防御力down", ("净化",)),
    ("随机目标", ("减伤", "护盾", "回避")),
    ("多段", ("减伤", "护盾", "回避")),
    ("乱击", ("减伤", "护盾", "回避")),
    ("高扬", ("驱散",)),
    ("攻击力up", ("驱散",)),
    ("防御力up", ("驱散",)),
    ("即死", ("即死回避", "复活")),
    ("奥义值减少", ("奥义加速",)),
    ("奥义值降低", ("奥义加速",)),
    ("奥义值down", ("奥义加速",)),
    ("奥义封印", ("奥义加速",)),
    ("次伤害", ("连击", "追击", "必TA")),
)

#: Boss 文本里的免疫/无效语境，命中词附近出现时不算需求
_BOSS_NEGATION = ("无效", "免疫", "不可", "耐性", "抵抗", "不会", "无法", "MISS")

_HEAL_TAGS = frozenset({"净化", "预防盾", "弱体免疫", "回复"})
_TANK_TAGS = frozenset({"减伤", "护盾", "回避"})
_DEBUFF_TAGS = frozenset({"驱散", "破防", "弱体赋予"})
_DPS_TAGS = frozenset({"连击", "追击", "必TA", "奥义加速"})


def _as_list(value: Any) -> list[str]:
    """兼容历史双重编码：jsonb 列可能读成 JSON 字符串。"""
    if isinstance(value, list):
        return [str(item) for item in value]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return []
        if isinstance(parsed, list):
            return [str(item) for item in parsed]
    return []


def _counts(char: dict[str, Any]) -> dict[str, int]:
    raw = char.get("tag_counts") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return {}
    if not isinstance(raw, dict):
        return {}
    return {str(tag): int(value or 0) for tag, value in raw.items()}


def _mentions(text: str, keyword: str) -> bool:
    """命中关键词且附近不是「免疫/无效/耐性」这类否定语境。"""
    start = 0
    while True:
        index = text.find(keyword, start)
        if index < 0:
            return False
        tail = text[index + len(keyword) : index + len(keyword) + 4]
        head = text[max(0, index - 3) : index]
        if not any(token in tail for token in _BOSS_NEGATION) and not any(
            token in head for token in _BOSS_NEGATION
        ):
            return True
        start = index + len(keyword)


def _boss_required_tags(actions: list[dict[str, Any]]) -> list[str]:
    text = "\n".join(str(action.get("body") or "") for action in actions).lower()
    tags: list[str] = []
    for keyword, mapped in _BOSS_TAG_RULES:
        if _mentions(text, keyword.lower()):
            for tag in mapped:
                if tag not in tags:
                    tags.append(tag)
    return tags


def _needs(required_tags: list[str], user_roles: list[str] | None) -> list[str]:
    needs: list[str] = []

    def add(role: str) -> None:
        if role not in needs:
            needs.append(role)

    for tag in required_tags:
        if tag in _HEAL_TAGS:
            add("治疗")
        elif tag in _TANK_TAGS:
            add("坦克")
        elif tag in _DEBUFF_TAGS:
            add("弱体")
        elif tag in _DPS_TAGS:
            add("输出")
    for role in user_roles or []:
        add(role)
    for role in _CORE_NEEDS:
        add(role)
    return needs


def _score(
    char: dict[str, Any],
    *,
    needed_tags: list[str],
    wanted_tags: list[str],
    target_element: str | None,
    resisted: bool,
) -> float:
    roles = [str(role) for role in (char.get("roles") or [])]
    role = min(sum(_ROLE_WEIGHTS.get(role, 0.8) for role in roles) / 2.5, 1.0)
    counts = _counts(char)

    def hit(tags: list[str], cap: int) -> float:
        if not tags:
            return 0.0
        return min(
            sum(min(counts.get(tag, 0), cap) for tag in tags) / len(tags), 1.0
        )

    tags = max(hit(needed_tags, 3), hit(wanted_tags, 2))
    density = min(sum(counts.values()) / 8, 1.0)
    if target_element is None:
        element = 0.5
    else:
        element = 1.0 if char.get("element") == target_element else 0.0
    score = 0.35 * role + 0.35 * tags + 0.15 * density + 0.15 * element
    if resisted and "弱体" in roles:
        score -= 0.05
    return score


def _normalize_token(token: str) -> str:
    text = (token or "").strip()
    for separator in ("（", "("):
        text = text.split(separator)[0].strip()
    return text


def _token_matches(name: str, token: str) -> bool:
    normalized = _normalize_token(token)
    return bool(normalized) and (normalized == name or normalized in name)


def _is_excluded(char: dict[str, Any], exclude: list[str] | None) -> bool:
    name = str(char.get("name") or "")
    return any(_token_matches(name, token) for token in exclude or [])


def _match_name(chars: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    token = (name or "").strip()
    if not token:
        return None
    normalized = _normalize_token(token)
    exact = [
        char for char in chars if char.get("name") in {token, normalized}
    ]
    if exact:
        return exact[0]
    partial = [
        char for char in chars if _token_matches(str(char.get("name") or ""), token)
    ]
    return partial[0] if partial else None


def _can_add(char: dict[str, Any], selected: list[dict[str, Any]]) -> bool:
    roles = char.get("roles") or []
    if not roles:
        return True
    counts = Counter(
        role for member in selected for role in (member.get("roles") or [])
    )
    return all(counts[role] < _MAX_SAME_ROLE for role in roles)


def _select_members(  # noqa: PLR0913, C901 - 组队输入正交，流程线性
    chars: list[dict[str, Any]],
    all_chars: list[dict[str, Any]],
    *,
    needs: list[str],
    needed_tags: list[str],
    wanted_tags: list[str],
    target_element: str | None,
    resisted: bool,
    exclude: list[str] | None,
    must_include: list[str] | None,
    assumptions: list[str],
) -> list[dict[str, Any]]:
    pool = [char for char in chars if not _is_excluded(char, exclude)]
    selected: list[dict[str, Any]] = []

    for name in must_include or []:
        char = _match_name(pool, name) or _match_name(all_chars, name)
        if char is None or char in selected:
            continue
        selected.append(char)
        if target_element and char.get("element") != target_element:
            assumptions.append(
                f"「{char.get('name')}」不是{target_element}属性，按你的要求保留。"
            )

    def best(candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
        if not candidates:
            return None
        return max(
            candidates,
            key=lambda char: (
                _score(
                    char,
                    needed_tags=needed_tags,
                    wanted_tags=wanted_tags,
                    target_element=target_element,
                    resisted=resisted,
                ),
                -int(char.get("character_id") or 0),
            ),
        )

    for need in needs:
        if len(selected) >= _MAX_MEMBERS:
            break
        if any(need in (member.get("roles") or []) for member in selected):
            continue
        candidates = [
            char
            for char in pool
            if char not in selected
            and need in (char.get("roles") or [])
            and _can_add(char, selected)
        ]
        picked = best(candidates)
        if picked is not None:
            selected.append(picked)

    while len(selected) < _MAX_MEMBERS:
        picked = best(
            [
                char
                for char in pool
                if char not in selected and _can_add(char, selected)
            ]
        )
        if picked is None:
            break
        selected.append(picked)

    return selected[:_MAX_MEMBERS]


def _job_roles(support: str) -> list[str]:
    text = support or ""
    roles: list[str] = []
    if "回复力" in text:
        roles.append("治疗")
    if "防御力" in text:
        roles.append("坦克")
    if any(keyword in text for keyword in ("攻击力", "技能伤害", "DA", "TA")):
        roles.append("输出")
    if "奥义值" in text:
        roles.append("辅助")
    if "MODE" in text:
        roles.append("弱体")
    return roles


async def _select_job(
    pool: asyncpg.Pool,
    *,
    covered: set[str],
    needs: list[str],
    required_tags: list[str],
) -> dict[str, Any] | None:
    rows = await pool.fetch(
        "SELECT job_key, name, support FROM gbf_job ORDER BY job_key"
    )
    if not rows:
        return None
    missing = [role for role in needs if role not in covered]

    def score(row: asyncpg.Record) -> tuple[int, int, int, int, str]:
        support = row["support"] or ""
        roles = _job_roles(support)
        offense = 1 if any(
            keyword in support for keyword in ("攻击力", "技能伤害")
        ) else 0
        return (
            sum(1 for role in missing if role in roles),
            sum(1 for tag in required_tags if tag and tag in support),
            offense,
            -len(row["name"] or ""),
            row["job_key"],
        )

    best = max(rows, key=score)
    roles = _job_roles(best["support"] or "")
    filled = [role for role in missing if role in roles]
    if filled:
        reason = f"应援效果补队伍的{'/'.join(filled)}缺口"
    elif best["support"]:
        reason = f"应援效果：{best['support']}"
    else:
        reason = "补主角位"
    return {
        "name": best["name"],
        "support": best["support"] or "",
        "reason": reason,
    }


def _member_payload(
    char: dict[str, Any], required_tags: list[str]
) -> dict[str, Any]:
    roles = [str(role) for role in (char.get("roles") or [])]
    counts = _counts(char)
    hits = [tag for tag in required_tags if counts.get(tag)]
    if hits:
        reason = f"{'/'.join(roles) or '定位未知'}；补足机制需求：{'、'.join(hits[:3])}"
    else:
        reason = f"{'/'.join(roles) or '定位未知'}；按定位与标签密度综合排序"
    return {
        "name": char.get("name"),
        "element": char.get("element"),
        "roles": roles,
        "tags": [str(tag) for tag in (char.get("tags") or [])][:6],
        "reason": reason,
    }


async def build_team(  # noqa: PLR0913, PLR0912, PLR0915, C901 - 输入正交，分支线性
    pool: asyncpg.Pool,
    *,
    element: str | None = None,
    boss: str | None = None,
    roles: list[str] | None = None,
    tags: list[str] | None = None,
    exclude: list[str] | None = None,
    must_include: list[str] | None = None,
    playstyle: str | None = None,
) -> dict[str, Any]:
    """按副本 + 打法组队；没有攻略库时退回属性/机制通用推荐。"""
    if boss:
        raid = find_raid(boss)
        if raid is not None:
            return await build_raid_team(
                pool,
                raid,
                playstyle=playstyle,
                element=element,
                exclude=exclude,
                must_include=must_include,
            )

    assumptions: list[str] = ["按全图鉴推荐，不考虑你的实际持有角色。"]
    if playstyle:
        assumptions.append(
            f"这个本还没有攻略库，打法「{playstyle}」只能作为标签参考。"
        )
    boss_row: dict[str, Any] | None = None
    boss_error = ""
    if boss:
        rows = await find_boss(pool, boss)
        if rows:
            boss_row = await fetch_boss(pool, rows[0]["boss_key"])
        else:
            boss_error = f"wiki 里没有找到 Boss「{boss}」，按属性/通用队推荐。"
            assumptions.append(boss_error)

    if boss_row:
        required_tags = _boss_required_tags(boss_row.get("actions") or [])
        resisted = _as_list(boss_row.get("weak_resist"))
        boss_context: dict[str, Any] | None = {
            "title": boss_row.get("title") or boss_row.get("boss_key"),
            "element": boss_row.get("element") or "",
            "required_tags": required_tags,
            "resisted": resisted,
        }
    else:
        required_tags = [str(tag) for tag in (tags or [])]
        resisted = []
        boss_context = None

    if resisted:
        assumptions.append(
            f"Boss 弱体耐性：{'、'.join(resisted[:5])}，弱体角色权重下调。"
        )

    target_element = (element or "").strip() or None
    if target_element is None and boss_row and boss_row.get("element"):
        target_element = _COUNTERS.get(str(boss_row["element"]).strip())
        if target_element:
            boss_element = str(boss_row["element"]).strip()
            assumptions.append(
                f"Boss 是{boss_element}属性，按克制关系推荐{target_element}属性。"
            )
    if target_element is None:
        assumptions.append("没有指定属性，按全属性通用队推荐。")

    candidates = await find_candidates(pool, limit=1000)
    if target_element:
        in_element = [
            char for char in candidates if char.get("element") == target_element
        ]
    else:
        in_element = candidates

    needs = _needs(required_tags, roles)
    selected = _select_members(
        in_element,
        candidates,
        needs=needs,
        needed_tags=required_tags,
        wanted_tags=[str(tag) for tag in (tags or [])],
        target_element=target_element,
        resisted=bool(resisted),
        exclude=exclude,
        must_include=must_include,
        assumptions=assumptions,
    )

    covered: set[str] = set()
    for char in selected:
        covered.update(str(role) for role in (char.get("roles") or []))
    job = await _select_job(
        pool, covered=covered, needs=needs, required_tags=required_tags
    )

    members = [_member_payload(char, required_tags) for char in selected]
    substitute: dict[str, Any] | None = None
    remaining = [
        char
        for char in in_element
        if char not in selected and not _is_excluded(char, exclude)
    ]
    if remaining:
        best_left = max(
            remaining,
            key=lambda char: (
                _score(
                    char,
                    needed_tags=required_tags,
                    wanted_tags=[str(tag) for tag in (tags or [])],
                    target_element=target_element,
                    resisted=bool(resisted),
                ),
                -int(char.get("character_id") or 0),
            ),
        )
        substitute = _member_payload(best_left, required_tags)
        substitute["reason"] = f"替补；{substitute['reason']}"

    if exclude:
        assumptions.append(f"已排除：{'、'.join(exclude)}。")

    return {
        "element": target_element,
        "boss": boss_context,
        "job": job,
        "members": members,
        "substitute": substitute,
        "assumptions": assumptions,
    }


async def _profile(
    pool: asyncpg.Pool, name: str
) -> dict[str, Any] | None:
    rows = await find_character(pool, name, limit=1)
    if not rows:
        return None
    row = await pool.fetchrow(
        """
        SELECT character_id, name, element, roles, tags, tag_counts
        FROM gbf_character
        WHERE character_id = $1
        """,
        rows[0]["character_id"],
    )
    return dict(row) if row is not None else None


def _similarity(
    target: dict[str, Any],
    char: dict[str, Any],
    *,
    required_tags: list[str],
    required_roles: list[str] | None,
) -> float:
    target_roles = set(target.get("roles") or [])
    char_roles = set(char.get("roles") or [])
    union = target_roles | char_roles
    role = len(target_roles & char_roles) / len(union) if union else 0.0

    target_counts = _counts(target)
    char_counts = _counts(char)
    shared = set(target_counts) & set(char_counts)
    tag = (
        sum(min(target_counts[tag], char_counts[tag]) for tag in shared)
        / max(sum(target_counts.values()), 1)
    )
    need = 0.0
    if required_tags:
        need = min(
            sum(min(char_counts.get(tag, 0), 2) for tag in required_tags)
            / len(required_tags),
            1.0,
        )
    roles_ok = (
        1.0
        if not required_roles or set(required_roles) & char_roles
        else 0.0
    )
    return 0.45 * role + 0.35 * tag + 0.15 * need + 0.05 * roles_ok


async def find_alternatives(  # noqa: PLR0913 - 替代条件彼此正交
    pool: asyncpg.Pool,
    name: str,
    *,
    element: str | None = None,
    roles: list[str] | None = None,
    tags: list[str] | None = None,
    exclude: list[str] | None = None,
    limit: int = 3,
) -> dict[str, Any]:
    """给指定角色找功能相近的下位替代。"""
    target = await _profile(pool, name)
    if target is None:
        return {"target": None, "alternatives": []}

    curated = None
    if not (element and target.get("element") and element != target.get("element")):
        curated = find_member_substitutes(name)
    if curated is not None:
        curated_subs = list(curated["substitutes"])
        alternatives = [
            {
                "name": member.name,
                "element": target.get("element") or "",
                "roles": [],
                "shared_tags": [],
                "missing_tags": [],
                "reason": member.why,
            }
            for member in curated_subs
        ]
        return {
            "target": {
                "name": target.get("name"),
                "element": target.get("element"),
                "roles": [str(role) for role in (target.get("roles") or [])],
                "tags": [str(tag) for tag in (target.get("tags") or [])][:8],
            },
            "alternatives": alternatives,
            "source": f"{curated['raid']} / {curated['play']}",
            "note": curated["note"] if not alternatives else "",
        }

    target_element = (element or "").strip() or target.get("element")
    candidates = [
        char
        for char in await find_candidates(pool, limit=1000)
        if char.get("character_id") != target.get("character_id")
        and not _is_excluded(char, exclude)
    ]
    same_element = [
        char for char in candidates if char.get("element") == target_element
    ]
    if same_element:
        pool_chars = same_element
    elif (element or "").strip():
        pool_chars = []
    else:
        pool_chars = candidates
    required_tags = [str(tag) for tag in (tags or [])]

    scored = [
        (
            _similarity(
                target,
                char,
                required_tags=required_tags,
                required_roles=roles,
            ),
            char,
        )
        for char in pool_chars
    ]
    scored.sort(key=lambda item: (-item[0], int(item[1].get("character_id") or 0)))

    alternatives: list[dict[str, Any]] = []
    target_tags = [str(tag) for tag in (target.get("tags") or [])]
    for _, char in scored[: max(1, min(limit, 10))]:
        shared = [
            tag for tag in target_tags if tag in set(char.get("tags") or [])
        ]
        missing = [
            tag for tag in target_tags if tag not in set(char.get("tags") or [])
        ]
        if missing:
            reason = (
                f"同为{'/'.join(char.get('roles') or []) or '定位未知'}；"
                f"保留{'、'.join(shared[:3]) or '部分能力'}，"
                f"缺{'、'.join(missing[:3])}"
            )
        else:
            reason = (
                f"同为{'/'.join(char.get('roles') or []) or '定位未知'}；"
                "定位与能力基本对齐"
            )
        alternatives.append(
            {
                "name": char.get("name"),
                "element": char.get("element"),
                "roles": [str(role) for role in (char.get("roles") or [])],
                "shared_tags": shared,
                "missing_tags": missing[:6],
                "reason": reason,
            }
        )

    return {
        "target": {
            "name": target.get("name"),
            "element": target.get("element"),
            "roles": [str(role) for role in (target.get("roles") or [])],
            "tags": target_tags[:8],
        },
        "alternatives": alternatives,
    }

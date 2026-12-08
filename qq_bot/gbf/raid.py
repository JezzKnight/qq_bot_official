"""把副本攻略库与数据库里的角色/Boss 拼成可回答的结果。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from qq_bot.gbf.query import fetch_boss, find_character

if TYPE_CHECKING:
    import asyncpg

    from qq_bot.gbf.playbooks import Member, Play, Raid

#: 用户口语 → 攻略库 tags
_PLAYSTYLE_ALIASES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("fa", "全自动", "挂机", "自动"), ("FA",)),
    (("速刷", "周回", "0键", "0 键"), ("速刷", "周回")),
    (("蓝箱", "青箱", "到线", "400万", "400 万", "贡献线"), ("蓝箱",)),
    (("1t", "1 t", "1回合", "1 回合", "最速"), ("1T蓝箱",)),
    (("3t", "3 t", "3回合", "3 回合"), ("3T蓝箱",)),
    (("残业", "加班", "继续打"), ("残业",)),
    (("手操", "手动", "开荒", "高难"), ("手操", "开荒", "高难")),
    (("跑t", "跑 t", "跑t轴"), ("跑T",)),
    (("solo", "单刷", "单人"), ("solo",)),
    (("旧版", "旧轴", "老人"), ("旧版",)),
    (("奥义", "奥义轴"), ("奥义轴",)),
    (("通常", "通常轴", "平a", "普攻"), ("通常轴",)),
    (("技伤", "技伤轴", "技能伤害"), ("技伤轴",)),
    (("混伤", "混伤轴"), ("混伤轴",)),
    (("减速", "减速轴", "lo条", "lo 条", "limit over"), ("减速轴",)),
    (("自发", "开车", "发车"), ("自发",)),
    (("救援", "修车", "救场"), ("救援",)),
)


def normalize_playstyle(text: str | None) -> set[str]:
    """把口语打法归一成攻略库 tags；没写就返回空集。"""
    value = (text or "").strip().lower()
    if not value:
        return set()
    tags: set[str] = set()
    for keywords, mapped in _PLAYSTYLE_ALIASES:
        if any(keyword in value for keyword in keywords):
            tags.update(mapped)
    return tags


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


def _normalize_token(token: str) -> str:
    text = (token or "").strip()
    for separator in ("（", "("):
        text = text.split(separator)[0].strip()
    return text


def _matches(token: str, person: dict[str, Any]) -> bool:
    normalized = _normalize_token(token)
    name = str(person.get("name") or "")
    cid = person.get("character_id") or person.get("cid")
    return bool(normalized) and (
        normalized == str(cid) or normalized == name or normalized in name
    )


def _is_excluded(person: dict[str, Any], exclude: list[str] | None) -> bool:
    return any(_matches(token, person) for token in exclude or [])


async def _load_people(
    pool: asyncpg.Pool, members: tuple[Member, ...]
) -> list[dict[str, Any]]:
    ids = [member.cid for member in members if member.cid]
    rows: dict[int, dict[str, Any]] = {}
    if ids:
        async with pool.acquire() as conn:
            for row in await conn.fetch(
                """
                SELECT character_id, name, element, roles, tags
                FROM gbf_character
                WHERE character_id = ANY($1)
                """,
                ids,
            ):
                rows[int(row["character_id"])] = dict(row)
    result: list[dict[str, Any]] = []
    for member in members:
        row = rows.get(member.cid or 0, {})
        result.append(
            {
                "cid": member.cid,
                "name": row.get("name") or member.name,
                "element": row.get("element") or "",
                "roles": [str(role) for role in (row.get("roles") or [])],
                "tags": [str(tag) for tag in (row.get("tags") or [])][:5],
                "why": member.why,
            }
        )
    return result


def _substitutes_for(play: Play, cid: int | None) -> tuple[Member, ...]:
    if cid is None:
        return ()
    for key, members in play.substitutes:
        if key == cid:
            return members
    return ()


def _substitute_note(play: Play, cid: int | None) -> str:
    if cid is None:
        return ""
    for key, note in play.substitute_notes:
        if key == cid:
            return note
    return ""


def _pick_substitute(
    play: Play,
    member: dict[str, Any],
    *,
    selected: set[int],
    exclude: list[str] | None,
) -> dict[str, Any] | None:
    for candidate in _substitutes_for(play, member.get("cid")):
        if candidate.cid in selected or _is_excluded(
            {"character_id": candidate.cid, "name": candidate.name}, exclude
        ):
            continue
        return {
            "cid": candidate.cid,
            "name": candidate.name,
            "element": member.get("element") or "",
            "roles": [],
            "tags": [],
            "why": f"替代{member['name']}：{candidate.why}",
        }
    return None


async def _resolve_roster(
    pool: asyncpg.Pool,
    play: Play,
    members: tuple[Member, ...],
    backline: tuple[Member, ...],
    *,
    exclude: list[str] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    warnings: list[str] = []
    loaded_members = await _load_people(pool, members)
    loaded_backline = await _load_people(pool, backline)
    selected = {
        int(item["cid"])
        for item in (*loaded_members, *loaded_backline)
        if item.get("cid")
    }
    resolved: list[dict[str, Any]] = []
    for member in loaded_members:
        if not _is_excluded(member, exclude):
            resolved.append(member)
            continue
        substitute = _pick_substitute(
            play, member, selected=selected, exclude=exclude
        )
        if substitute is None:
            note = _substitute_note(play, member.get("cid"))
            warnings.append(
                note
                or f"「{member['name']}」被排除，攻略库里没有可直接替换的下位角色。"
            )
            continue
        selected.add(int(substitute["cid"]))
        resolved.append(substitute)
        warnings.append(f"「{member['name']}」→「{substitute['name']}」")

    resolved_backline: list[dict[str, Any]] = []
    for member in loaded_backline:
        if not _is_excluded(member, exclude):
            resolved_backline.append(member)
            continue
        substitute = _pick_substitute(
            play, member, selected=selected | set(), exclude=exclude
        )
        if substitute is None:
            note = _substitute_note(play, member.get("cid"))
            warnings.append(
                note or f"后排「{member['name']}」被排除，模板里没有现成替代。"
            )
            continue
        resolved_backline.append(substitute)
        warnings.append(f"后排「{member['name']}」→「{substitute['name']}」")
    return resolved, resolved_backline, warnings


async def _resolve_play(
    pool: asyncpg.Pool,
    play: Play,
    *,
    exclude: list[str] | None,
) -> dict[str, Any]:
    members, backline, warnings = await _resolve_roster(
        pool, play, play.members, play.backline, exclude=exclude
    )
    variants = []
    for variant in play.variants:
        v_members, v_backline, v_warnings = await _resolve_roster(
            pool, play, variant.members, variant.backline, exclude=exclude
        )
        variants.append(
            {
                "name": variant.name,
                "job": variant.job,
                "note": variant.note,
                "members": v_members,
                "backline": v_backline,
                "warnings": v_warnings,
            }
        )
    return {
        "name": play.name,
        "tags": list(play.tags),
        "summary": play.summary,
        "job": play.job,
        "job_note": play.job_note,
        "members": members,
        "backline": backline,
        "variants": variants,
        "rotation": list(play.rotation),
        "checks": list(play.checks),
        "tips": list(play.tips),
        "warnings": warnings,
    }


async def _resolve_extra(
    pool: asyncpg.Pool, must_include: list[str] | None
) -> list[dict[str, Any]]:
    extras: list[dict[str, Any]] = []
    for token in must_include or []:
        rows = await find_character(pool, token, limit=1)
        if not rows:
            extras.append({"cid": None, "name": token, "element": "", "roles": []})
            continue
        extras.append(
            {
                "cid": int(rows[0]["character_id"]),
                "name": rows[0].get("name"),
                "element": rows[0].get("element") or "",
                "roles": [],
            }
        )
    return extras


async def _raid_header(pool: asyncpg.Pool, raid: Raid) -> dict[str, Any]:
    boss = await fetch_boss(pool, raid.key)
    return {
        "title": raid.title,
        "aliases": list(raid.aliases),
        "key": raid.key,
        "element": raid.element,
        "counter": raid.counter,
        "rank": raid.rank,
        "party_size": raid.party_size,
        "difficulty": raid.difficulty,
        "level": (boss or {}).get("level") or raid.level,
        "hp": (boss or {}).get("hp") or raid.hp,
        "weak_resist": _as_list((boss or {}).get("weak_resist")),
        "mechanics": list(raid.mechanics),
    }


async def build_raid_team(  # noqa: PLR0913 - 输入彼此正交
    pool: asyncpg.Pool,
    raid: Raid,
    *,
    playstyle: str | None = None,
    element: str | None = None,
    exclude: list[str] | None = None,
    must_include: list[str] | None = None,
) -> dict[str, Any]:
    """按副本 + 打法返回攻略模板；没有匹配打法时返回全部打法。"""
    assumptions: list[str] = [
        "按全图鉴推荐，不考虑你的实际持有角色。",
        "攻略库只含角色与主角职业，不含武器盘/召唤石。",
    ]
    assumptions.extend(raid.notes)

    wanted = normalize_playstyle(playstyle)
    raw = (playstyle or "").strip()
    if wanted:
        plays = [
            play
            for play in raid.plays
            if wanted & set(play.tags) or (raw and raw in play.name)
        ]
    elif raw:
        plays = [play for play in raid.plays if raw in play.name]
    else:
        plays = list(raid.plays)
    if not plays:
        plays = list(raid.plays)
        assumptions.append(
            f"没有识别出打法「{playstyle}」，先把所有打法都列出来。"
        )

    target_element = (element or "").strip() or raid.counter
    if element and raid.counter and element.strip() != raid.counter:
        assumptions.append(
            f"这个本通常用{raid.counter}属性；{element.strip()}属性只能参考机制需求，"
            "不保证周回效率。"
        )
    if raid.counter is None:
        assumptions.append("这个本不限制属性；按机制需求选队伍即可。")

    payloads = []
    for play in plays:
        payload = await _resolve_play(pool, play, exclude=exclude)
        payloads.append(payload)

    extras = await _resolve_extra(pool, must_include)
    present = {
        member.get("cid")
        for play in payloads
        for variant in play["variants"]
        for member in (*variant["members"], *variant["backline"])
    }
    present.update(
        member.get("cid")
        for play in payloads
        for member in (*play["members"], *play["backline"])
    )
    extras = [item for item in extras if item.get("cid") not in present]
    if exclude:
        assumptions.append(f"已排除：{'、'.join(exclude)}。")
    if extras:
        assumptions.append(
            "额外要求上场："
            + "、".join(item["name"] or "" for item in extras)
            + "；模板里没有固定位置，需要你按实际队伍调整。"
        )

    return {
        "mode": "raid",
        "element": target_element,
        "raid": await _raid_header(pool, raid),
        "plays": payloads,
        "extra": extras,
        "assumptions": assumptions,
    }

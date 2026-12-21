"""群聊回复模型的结构化上下文：历史是观察记录，trigger 是本轮任务。"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from qq_bot.chat.conversation import topic_tokens
from qq_bot.memory.glossary import match_terms
from qq_bot.memory.memory_config import get_memory_config
from qq_bot.memory.naming import resolve_mentions
from qq_bot.memory.profiles import memory_category
from qq_bot.memory.selection import pick_memories
from qq_bot.memory.token_est import estimate_tokens

if TYPE_CHECKING:
    from collections.abc import Callable

    from qq_bot.memory.assembler import ContextParts
    from qq_bot.platform.ports import Incoming

logger = logging.getLogger(__name__)
_IDENTITY = re.compile(r"^<user identity[^>]*?/>(?:\n|\s*)")
_CORE_CATEGORIES = {"communication", "interaction"}


def _time_text(value: datetime | str | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else value


def _profile_value(row: dict) -> str:
    value = row.get("value", row.get("content", ""))
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _legacy_profile(row: dict) -> dict:
    key = str(row.get("key", ""))
    value = str(row.get("content", ""))
    return {
        "key": key,
        "value": value,
        "category": memory_category(key, value, str(row.get("mem_type", "fact"))),
        "origin": "legacy",
        "status": "active",
    }


def _relevance(row: dict, text: str) -> int:
    haystack = f"{row.get('key', '')} {_profile_value(row)}"
    return len(topic_tokens(haystack) & topic_tokens(text))


def select_profile_rows(rows: list[dict], *, text: str, current: bool) -> list[dict]:
    """当前发言人先选交流习惯，再选与话题相关的属性。"""
    active = [row for row in rows if row.get("status") == "active"]
    active.sort(
        key=lambda row: (row.get("origin") != "explicit", not row.get("group_id"))
    )
    unique = {}
    for row in active:
        unique.setdefault(row["key"], row)
    active = list(unique.values())
    core = [row for row in active if row.get("category") in _CORE_CATEGORIES]
    related = [
        row
        for row in active
        if row.get("category") not in _CORE_CATEGORIES and _relevance(row, text) > 0
    ]
    related.sort(
        key=lambda row: (-_relevance(row, text), row.get("origin") != "explicit")
    )
    config = get_memory_config().profiles
    chosen = (
        core[: config.current_communication_limit]
        + related[: config.current_topic_limit]
        if current
        else (related + core)[: config.mentioned_limit]
    )
    return [
        {
            "category": row.get("category"),
            "key": row["key"],
            "value": _profile_value(row),
            "origin": row.get("origin", "legacy"),
        }
        for row in chosen
    ]


async def load_profile_rows(repo: Any, uid: str, gid: str | None) -> list[dict]:
    """画像和旧个人记忆统一读取，已迁移的键避免重复注入。"""
    try:
        rows = await repo.list_profile_attributes(
            user_id=uid, group_id=gid, include_inactive=True
        )
    except Exception:
        logger.warning("画像属性读取失败，回退已有个人记忆", exc_info=True)
        rows = []
    legacy = await repo.list_memories(
        user_id=uid,
        group_id=gid,
        fresh_within_days=get_memory_config().retention.memory_stale_days,
    )
    active_group = {
        r["key"]
        for r in rows
        if r.get("group_id") == gid and r.get("status") == "active"
    }
    group_withdrawals = {
        r["key"]
        for r in rows
        if gid is not None
        and r.get("group_id") == gid
        and r.get("status") == "withdrawn"
    } - active_group
    rows = [
        r
        for r in rows
        if not (r.get("group_id") is None and r["key"] in group_withdrawals)
    ]
    seen = {
        row["key"]
        for row in rows
        if row.get("status") == "active" or row.get("origin") == "explicit"
    }
    return list(rows) + [
        _legacy_profile(row)
        for row in legacy
        if row["scope_kind"] == "user"
        and row["scope_id"] == uid
        and row["key"] not in seen
    ]


async def _load_relevant_profiles(
    repo: Any, *, group_id: str, current_id: str, relevant_ids: list[str], text: str
) -> dict[str, list[dict]]:
    profiles: dict[str, list[dict]] = {}
    for uid in dict.fromkeys([current_id, *relevant_ids]):
        if not uid or uid == "self":
            continue
        try:
            rows = await load_profile_rows(repo, uid, group_id)
        except Exception:
            logger.warning("成员画像读取失败，跳过该成员画像", exc_info=True)
            continue
        for item in select_profile_rows(rows, text=text, current=uid == current_id):
            if (
                estimate_tokens(json.dumps(profiles, ensure_ascii=False))
                + estimate_tokens(json.dumps(item, ensure_ascii=False))
                > get_memory_config().profiles.injection_max_tokens
            ):
                break
            profiles.setdefault(uid, []).append(item)
    return profiles


async def _group_knowledge(
    repo: Any, gid: str, uid: str, text: str, *, glossary: bool
) -> dict:
    rows = await repo.list_memories(
        user_id=uid,
        group_id=gid,
        fresh_within_days=get_memory_config().retention.memory_stale_days,
    )
    group_rows = [
        r for r in rows if r["scope_kind"] == "group" and r["scope_id"] == gid
    ]
    facts = [{"key": r["key"], "text": r["content"]} for r in pick_memories(group_rows)]
    terms = await repo.list_glossary(gid) if glossary else []
    return {
        "facts": facts,
        "glossary": [
            {"term": r["term"], "definition": r["definition"]}
            for r in match_terms(terms, text)
        ],
    }


def _history_records(
    parts: ContextParts,
) -> tuple[dict[str, dict], list[dict], dict[str, str]]:
    participants: dict[str, dict] = {"self": {"name": "大肥鱼", "kind": "self"}}
    history: list[dict] = []
    aliases: dict[str, str] = {}
    for index, message in enumerate(parts.as_history(), start=1):
        if message.role not in {"user", "assistant"}:
            continue
        mid = f"m{index}"
        if message.external_id:
            aliases[message.external_id] = mid
        sender = (
            "self"
            if message.role == "assistant"
            else str(message.sender_id or f"unknown-{index}")
        )
        if sender != "self":
            participants[sender] = {
                "name": message.sender_name or "群成员",
                "kind": message.speaker_kind or "unknown",
            }
        history.append(
            {
                "id": mid,
                "sender_id": sender,
                "time": _time_text(message.observed_at),
                "text": _IDENTITY.sub("", message.content or "", count=1),
                "mentions": message.mentions,
                "reply_to": message.reply_to,
                "media": message.media_types or [],
                "media_notes": message.media_notes or [],
            }
        )
    for row in history:
        row["reply_to"] = aliases.get(row["reply_to"])
    return participants, history, aliases


async def _name_references(
    repo: Any, gid: str, incoming: Incoming
) -> tuple[list[dict], list[str]]:
    try:
        matched, ambiguous = await resolve_mentions(
            repo, group_id=gid, text=incoming.text, exclude_uids={incoming.user_key}
        )
        return [{"text": m.matched, "user_id": str(m.uid)} for m in matched], ambiguous
    except Exception:
        logger.warning("成员指代解析失败，保留已知 @ 信息", exc_info=True)
        return [], []


async def _fill_members(
    repo: Any, gid: str, participants: dict[str, dict], relevant_ids: list[str]
) -> None:
    try:
        for member in await repo.list_members(gid):
            key = str(member["user_id"])
            if key in participants or key in relevant_ids:
                old = participants.get(key, {})
                kind = member.get("speaker_kind") or "unknown"
                participants[key] = {
                    "name": (
                        old.get("name")
                        if old.get("name") not in ("群成员", "未知用户")
                        else None
                    )
                    or member.get("card")
                    or member.get("nickname")
                    or "群成员",
                    "kind": old.get("kind")
                    if old.get("kind") not in (None, "unknown")
                    else kind,
                    "preferred_name": member.get("call") or old.get("preferred_name"),
                }
    except Exception:
        logger.warning("群成员资料读取失败，使用消息中的身份", exc_info=True)
    for mid in relevant_ids:
        participants.setdefault(mid, {"name": "群成员", "kind": "unknown"})


async def build_group_payload(  # noqa: PLR0913 -- 本轮上下文配置独立传入
    repo: Any,
    incoming: Incoming,
    parts: ContextParts,
    *,
    preferred_name: str | None,
    memory_enabled: bool,
    glossary_enabled: bool,
) -> tuple[dict[str, Any], dict[str, str]]:
    gid, uid = incoming.group_key or "", incoming.user_key
    participants, history, aliases = _history_records(parts)
    participants[uid] = {
        "name": incoming.display_name or "未知用户",
        "kind": incoming.speaker_kind,
        "preferred_name": preferred_name,
    }
    mentioned = [x for x in incoming.mentions or () if x != "self"]
    mentions_by_name, ambiguous = await _name_references(repo, gid, incoming)
    mentioned.extend(ref["user_id"] for ref in mentions_by_name)

    quoted_alias = aliases.get(incoming.reply_to or "")
    quoted_sender = next(
        (row["sender_id"] for row in history if row["id"] == quoted_alias), None
    )
    if quoted_sender and quoted_sender != "self":
        mentioned.append(quoted_sender)
    relevant_ids = list(dict.fromkeys(mentioned))
    await _fill_members(repo, gid, participants, relevant_ids)
    profiles, knowledge = {}, {}
    if memory_enabled:
        topic = "\n".join(
            [row["text"] for row in history[-6:] if row["sender_id"] in {uid, "self"}]
            + [incoming.text]
        )
        profiles = await _load_relevant_profiles(
            repo,
            group_id=gid,
            current_id=uid if participants[uid].get("kind") != "bot" else "",
            relevant_ids=[
                i for i in relevant_ids if participants[i].get("kind") != "bot"
            ],
            text=topic,
        )
        try:
            knowledge = await _group_knowledge(
                repo, gid, uid, incoming.text, glossary=glossary_enabled
            )
        except Exception:
            logger.warning("群公共记忆读取失败，跳过注入", exc_info=True)

    trigger = {
        "id": "current",
        "sender_id": uid,
        "time": _time_text(incoming.observed_at or datetime.now(UTC)),
        "text": incoming.text,
        "mentions": list(incoming.mentions or ()),
        "reply_to": quoted_alias,
        "kind": "automatic" if incoming.auto_reply else "direct",
        "media": [ref.kind for ref in incoming.images],
        "media_notes": [],
    }
    if incoming.hint:
        trigger["context_hint"] = incoming.hint
    if incoming.trigger_message_id:
        trigger["focus_message_id"] = "current"
        trigger["trigger_message_id"] = "current_at"
    payload = {
        "session": {"group_id": gid, "time": trigger["time"]},
        "participants": participants,
        "user_profiles": profiles,
        "group_knowledge": knowledge,
        "references": {"resolved": mentions_by_name, "ambiguous": ambiguous},
        "historical_summary": {"text": parts.summary} if parts.summary else None,
        "tool_records": [parts.notes] if parts.notes else [],
        "recent_messages": history,
        "trigger": trigger,
    }
    return payload, {alias: external for external, alias in aliases.items()}


def pack_group_payload(payload: dict, system_prompt: str, budget: int) -> str:
    """在序列化之前裁剪可选背景；始终保留完整触发消息和显式引用。"""
    system_tokens = estimate_tokens(system_prompt)

    def serialize() -> str:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))

    text = serialize()
    if system_tokens + estimate_tokens(text) <= budget:
        return text
    for key in (
        "historical_summary",
        "user_profiles",
        "group_knowledge",
        "tool_records",
    ):
        payload[key] = (
            None
            if key == "historical_summary"
            else ([] if key == "tool_records" else {})
        )
        text = serialize()
        if system_tokens + estimate_tokens(text) <= budget:
            return text
    quoted = payload["trigger"].get("reply_to")
    for row in list(payload["recent_messages"]):
        if row["id"] == quoted:
            continue
        payload["recent_messages"].remove(row)
        text = serialize()
        if system_tokens + estimate_tokens(text) <= budget:
            break
    # 引用和触发身份仍然保留，无关成员信息可释放预算。
    kept = {row["sender_id"] for row in payload["recent_messages"]}
    kept.update(payload["trigger"].get("mentions") or [])
    kept.update({payload["trigger"]["sender_id"], "self"})
    for ref in payload["references"]["resolved"]:
        kept.add(ref["user_id"])
    payload["participants"] = {
        key: value for key, value in payload["participants"].items() if key in kept
    }
    _trim_search_results(
        payload, system_tokens=system_tokens, budget=budget, serialize=serialize
    )
    return serialize()


def _trim_search_results(
    payload: dict[str, Any],
    *,
    system_tokens: int,
    budget: int,
    serialize: Callable[[], str],
) -> None:
    """最终预算兜底：必要时从末尾裁剪外部资料，保留状态与查询列表。"""
    results = payload.get("search_results")
    if not isinstance(results, dict) or not isinstance(results.get("sources"), list):
        return
    trimmed = False
    while results["sources"] and system_tokens + estimate_tokens(serialize()) > budget:
        results["sources"].pop()
        trimmed = True
    if trimmed:
        results["budget_trimmed"] = True
        if not results["sources"]:
            results["status"] = "empty"

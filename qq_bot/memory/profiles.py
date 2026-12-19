"""联合摘要输出校验与画像观察证据规则，不依赖数据库或模型客户端。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

_CATEGORIES = {"communication", "interaction", "interest", "fact"}
_KEY_PREFIXES = {
    "communication": "reply.",
    "interaction": "habit.",
    "interest": "interest.",
    "fact": "fact.",
}
_ORIGINS = {"explicit", "observed"}
_OPERATIONS = {"support", "contradict", "withdraw"}
_KEY = re.compile(r"[\w.:-]{1,128}")
_CST = ZoneInfo("Asia/Shanghai")
_MAX_VALUE_CHARS = 300
_COMMUNICATION_TERMS = (
    "reply",
    "response",
    "communication",
    "tone",
    "explain",
    "style",
    "回复",
    "回答",
    "解释",
    "交流",
    "说话",
    "语气",
)


def memory_category(key: str, value: str, mem_type: str) -> str:
    """将现有个人记忆工具参数映射到画像类别。"""
    if any(term in (key + value).lower() for term in _COMMUNICATION_TERMS):
        return "communication"
    return "interest" if mem_type == "preference" else "fact"


@dataclass(frozen=True)
class ProfileUpdate:
    user_id: str
    category: str
    key: str
    value: Any
    origin: str
    operation: str
    evidence_ids: tuple[int, ...]
    attribute_id: int | None = None


@dataclass(frozen=True)
class JointSummary:
    group_summary: str
    profile_updates: list[ProfileUpdate]
    rejected_count: int = 0


def _source_ids(
    refs: list, uid: str, eligible: dict[str, dict]
) -> tuple[int, ...] | None:
    ids = []
    texts = set()
    for ref in refs:
        message = eligible.get(ref) if isinstance(ref, str) else None
        if message is None or str(message.get("sender_id")) != uid:
            return None
        text = " ".join(str(message.get("content") or "").casefold().split())
        if text and text in texts:
            continue
        if text:
            texts.add(text)
        ids.append(message["id"])
    return tuple(dict.fromkeys(ids))


def _matching_attribute(raw: dict, group_id: str, existing: dict[int, dict]) -> bool:
    attr_id = raw.get("attribute_id")
    if attr_id is None:
        return raw.get("operation") == "support"
    if not isinstance(attr_id, int) or isinstance(attr_id, bool):
        return False
    row = existing.get(attr_id)
    return bool(
        row is not None
        and row["user_id"] == raw.get("user_id")
        and row["key"] == raw.get("key")
        and row["category"] == raw.get("category")
        and row["group_id"] in (None, group_id)
        and (raw.get("origin") != "observed" or row["group_id"] is not None)
    )


def _parse_update(
    raw: Any, group_id: str, eligible: dict[str, dict], existing: dict[int, dict]
) -> ProfileUpdate | None:
    if not isinstance(raw, dict):
        return None
    uid = raw.get("user_id")
    category, key, value = raw.get("category"), raw.get("key"), raw.get("value")
    origin, operation = raw.get("origin"), raw.get("operation")
    attr_id, refs = raw.get("attribute_id"), raw.get("evidence_message_ids")
    if (
        not isinstance(uid, str)
        or not uid
        or category not in _CATEGORIES
        or not isinstance(key, str)
        or not _KEY.fullmatch(key)
        or origin not in _ORIGINS
        or operation not in _OPERATIONS
        or not isinstance(refs, list)
        or not refs
    ):
        return None
    if (
        not _matching_attribute(raw, group_id, existing)
        or (operation == "withdraw" and origin != "explicit")
        or (attr_id is None and not key.startswith(_KEY_PREFIXES[category]))
    ):
        return None
    if operation == "withdraw" and value is None:
        value = existing[attr_id]["value"]
    if not isinstance(value, str) or not value.strip() or len(value) > _MAX_VALUE_CHARS:
        return None
    ids = _source_ids(refs, uid, eligible)
    if not ids:
        return None
    return ProfileUpdate(
        uid,
        category,
        key,
        value.strip(),
        origin,
        operation,
        ids,
        attr_id,
    )


def parse_joint_summary(
    text: str,
    *,
    group_id: str,
    messages: list[dict],
    profile_after: int,
    existing: list[dict],
) -> JointSummary:
    value = text.strip()
    fenced = re.fullmatch(
        r"```(?:json)?\s*\n(.*?)\n```", value, re.DOTALL | re.IGNORECASE
    )
    if fenced:
        value = fenced.group(1)
    data = json.loads(value)
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("group_summary"), str)
        or not data["group_summary"].strip()
        or not isinstance(data.get("profile_updates"), list)
    ):
        msg = "联合摘要缺少有效 group_summary 或 profile_updates"
        raise ValueError(msg)
    eligible = {
        f"m{row['id']}": row
        for row in messages
        if row["id"] > profile_after
        and row.get("role") == "user"
        and row.get("speaker_kind") == "human"
        and row.get("sender_id")
    }
    by_id = {row["id"]: row for row in existing}
    updates = []
    rejected = 0
    support_values = {}
    for raw in data["profile_updates"]:
        # 模型可以返回错误类型的 JSON 字段；单条候选失败不破坏有效摘要。
        try:
            update = _parse_update(raw, group_id, eligible, by_id)
        except (TypeError, KeyError, ValueError):
            update = None
        if update is None:
            rejected += 1
        else:
            if update.operation == "support":
                keys = [
                    (update.user_id, update.key, mid) for mid in update.evidence_ids
                ]
                if any(
                    support_values.get(key, update.value) != update.value
                    for key in keys
                ):
                    rejected += 1
                    continue
                support_values.update(dict.fromkeys(keys, update.value))
            updates.append(update)
    return JointSummary(data["group_summary"].strip(), updates, rejected)


def observed_is_active(
    evidence: list[dict],
    *,
    min_messages: int = 3,
    min_batches: int = 2,
    min_days: int = 2,
) -> bool:
    """重复的历史回放或同一批次连续追问不会立即形成生效画像。"""
    supports = {
        row["message_id"]: row
        for row in evidence
        if row.get("polarity") == "support" and row.get("source_kind") == "observed"
    }
    return (
        len(supports) >= min_messages
        and len({row["batch_id"] for row in supports.values()}) >= min_batches
        and len(
            {row["observed_at"].astimezone(_CST).date() for row in supports.values()}
        )
        >= min_days
    )

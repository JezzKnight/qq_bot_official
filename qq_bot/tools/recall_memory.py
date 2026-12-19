# ruff: noqa: E501   # 工具描述含中文长句，行宽超过 88 属有意为之
"""成员画像查询工具：按需读取指定成员的生效画像和兼容个人记忆。"""

import json

from qq_bot.services.memory_writing import get_memory

from .context import current_scope
from .registry import register_tool


@register_tool(
    name="recall_memory",
    description=(
        "读取指定群成员与本轮话题有关的长期画像和个人记忆。\n\n"
        "## 何时调用\n"
        "动态注入只覆盖：群公共记忆、当前发言人、本条消息按名字匹配到的成员。"
        "当你需要了解某个【其他】成员（既非当前发言人、也未被本条消息提及）的背景，"
        "且这份信息可能影响回答时，调用本工具查询该成员的长期记忆。\n\n"
        "## 参数\n"
        "target_uid：目标成员的 user_id，"
        "从群聊 JSON 的 participants 和 sender_id 中获取。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "target_uid": {
                "type": "string",
                "description": "目标群成员的 user_id，从 participants 或 sender_id 获取",
            },
            "query": {
                "type": "string",
                "description": "想了解的主题；省略时读取生效画像",
            },
        },
        "required": ["target_uid"],
    },
)
async def recall_memory(target_uid: str, query: str = "") -> str:
    """读取指定成员的个人长期记忆"""
    scope = current_scope.get() or ""
    if not scope.startswith("groups/"):
        return "该工具仅群聊可用"
    _, gid, current_uid = scope.split("/", 2)
    repo = await get_memory()
    if repo is None:
        return "记忆库暂时不可用"
    uid = target_uid
    if uid != current_uid:
        member = next(
            (row for row in await repo.list_members(gid) if row["user_id"] == uid),
            None,
        )
        if member is None or member.get("speaker_kind") == "bot":
            return "无法查询该成员的个人画像"

    from qq_bot.chat.group_context import load_profile_rows, select_profile_rows

    rows = await load_profile_rows(repo, uid, gid)
    entries = [r for r in rows if r.get("status") == "active"]
    if not entries:
        return f"成员 {target_uid} 暂无长期记忆"
    if query:
        selected = select_profile_rows(entries, text=query, current=True)
    else:
        selected = [
            {key: r.get(key) for key in ("category", "key", "value", "origin")}
            for r in entries[:20]
        ]
    return json.dumps({"user_id": uid, "profile": selected}, ensure_ascii=False)

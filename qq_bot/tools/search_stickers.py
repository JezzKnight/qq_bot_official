"""表情包检索工具：按当前表达意图返回候选表情包名称、标签与描述。"""

import json

from qq_bot.memory.stickers import rank_stickers
from qq_bot.services.memory_writing import get_memory

from .registry import register_tool

_LIMIT = 12
_QUERY_LIMIT = 200
_TAG_LIMIT = 8
_DESC_LIMIT = 120


@register_tool(
    name="search_stickers",
    description=(
        "按当前表达意图搜索可用表情包。\n\n"
        "## 何时调用\n"
        "想发表情但不确定有哪些可选时调用，例如表达无语、震惊、等饭、戳人等情绪或场景。\n\n"
        "## 规则\n"
        "- 返回 JSON 数组，每项只有 name、tags、description，最多 12 条。\n"
        "- 用返回结果里完整的 name 调用 send_sticker(name=...)，不要用文件名。\n"
        "- 只在确实想发表情时检索，不要每轮都调用。\n"
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "想表达的情绪或场景关键词，例如「无语」「震惊」「等饭」",
            }
        },
        "required": ["query"],
    },
)
async def search_stickers(query: str) -> str:
    """检索表情包，返回名称、标签和描述的紧凑 JSON。"""
    repo = await get_memory()
    if repo is None:
        return "[]"
    rows = await repo.list_stickers()
    ranked = rank_stickers(rows, (query or "")[:_QUERY_LIMIT], limit=_LIMIT)
    result = [
        {
            "name": str(row.get("name") or ""),
            "tags": [str(tag) for tag in (row.get("tags") or [])][:_TAG_LIMIT],
            "description": str(row.get("description") or "")[:_DESC_LIMIT],
        }
        for row in ranked
        if row.get("enabled", True)
    ]
    return json.dumps(result, ensure_ascii=False)

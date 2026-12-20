# ruff: noqa: E501   # 工具描述含中文长句，行宽超过 88 属有意为之
"""表情包发送工具：把选中的表情包排入本轮回复（文字之后发出）。"""

from qq_bot.memory.stickers import resolve
from qq_bot.services.memory_writing import get_memory
from qq_bot.services.sticker_sync import stickers_dir

from .context import current_pending_sticker
from .registry import register_tool


@register_tool(
    name="send_sticker",
    description=(
        "发送一个表情包。\n\n"
        "## 何时调用\n"
        "需要发表情时，先用 search_stickers(query=...) 检索，再用返回结果里完整的 name 调用本工具。"
        "例如无语、震惊、被要求跳舞、讨论食物（等饭）、自夸（最强）、被反复追问（干嘛猫）、"
        "伸手讨 token（token来）、戳人（戳戳）。"
        "不要每轮都发，只在真正贴合语境时用；表情包不能替代回答。\n\n"
        "## 规则\n"
        "- 每轮最多一次；已安排过再调用会被拒绝。\n"
        "- 表情包会在你本轮的文字回复**之后**发出，所以文字里不要写「（发了个表情）」之类的话。\n"
        "- name 必须使用 search_stickers 返回或本轮提示词表情包目录里的完整名称，不要用文件名或自行猜名。\n"
        "- 部分表情需要配合台词，按描述在正文中说出来。\n"
    ),
    parameters={
        "type": "object",
        "properties": {
            "name": {
                "type": "string",
                "description": "表情包完整名称，取自 search_stickers 返回值或本轮提示词里的表情包目录",
            }
        },
        "required": ["name"],
    },
)
async def send_sticker(name: str) -> str:
    """安排一个表情包在本轮回复末尾发送"""
    if current_pending_sticker.get() is not None:
        return "本轮已经安排过一个表情包了，不再重复发送"

    repo = await get_memory()
    if repo is None:
        return "表情包库暂时不可用"

    row = await repo.get_sticker_by_name(name)
    if row is None:
        row = resolve(await repo.list_stickers(), name)
    if row is None:
        return f"没有找到名为「{name}」的表情包"

    base = stickers_dir().resolve()
    path = (base / str(row["path"])).resolve()
    if not path.is_relative_to(base) or not path.is_file():
        return "该表情包文件不可用"

    # 保留原始字节（含 GIF），不做任何格式转换；文件名随队列一起保存。
    current_pending_sticker.set((str(row["name"]), path.read_bytes(), path.name))
    await repo.bump_sticker_usage(int(row["id"]))
    return f"已安排在本轮文字回复之后发送「{row['name']}」"

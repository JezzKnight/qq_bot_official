"""工具注册入口：导入即触发 register_tool，并聚合导出全部工具与上下文符号。"""

from .context import (
    SearchTracker,
    current_images,
    current_pending_images,
    current_pending_sticker,
    current_scope,
    current_search_tracker,
    current_sender_name,
    current_videos,
    queue_image,
)
from .gbf_tool import gbf_lookup
from .query_chat_history import query_chat_history
from .recall_memory import recall_memory
from .registry import TOOLS, get_tools_schema, register_tool
from .save_glossary import save_glossary
from .save_memory import save_memory
from .search_tool import search
from .send_sticker import send_sticker
from .set_my_name import set_my_name
from .video_tool import watch_video

__all__ = [
    "TOOLS",
    "SearchTracker",
    "current_images",
    "current_pending_images",
    "current_pending_sticker",
    "current_scope",
    "current_search_tracker",
    "current_sender_name",
    "current_videos",
    "gbf_lookup",
    "get_tools_schema",
    "query_chat_history",
    "queue_image",
    "recall_memory",
    "register_tool",
    "save_glossary",
    "save_memory",
    "search",
    "send_sticker",
    "set_my_name",
    "watch_video",
]

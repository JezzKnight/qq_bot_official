"""平台无关的接入端口：事件归一化后的 DTO 与回复通道协议。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from datetime import datetime


@dataclass(frozen=True)
class MediaRef:
    """消息里的媒体引用：图片/视频，二选一带 data（已下载）或 url（待下载/透传）。"""

    kind: Literal["image", "video"]
    data: bytes | None = None
    url: str | None = None
    quoted: bool = False  # 引用里的附件用于理解当前消息，不产生新的采集记录


@dataclass(frozen=True)
class PlatformCaps:
    """平台能力标志：功能模块据此降级，而不是散落 if platform == ...。"""

    can_see_all_group_messages: bool
    can_send_image: bool
    max_reply_parts: int


class ReplyTarget(Protocol):
    """回复通道：核心动作。"""

    max_parts: int

    async def text(self, content: str) -> None: ...

    async def passive(self, content: str) -> None:
        """立即发送一条被动回复，用于最终答复前的短提示。"""
        ...

    async def mention(self, user_key: str, content: str) -> None: ...

    async def image(self, data: bytes, name: str = "") -> None: ...

    async def finish(self) -> None: ...


@dataclass
class Incoming:
    """一条已归一化的用户消息。"""

    user_key: str
    group_key: str | None
    display_name: str | None
    text: str
    images: list[MediaRef]
    message_id: str
    reply: ReplyTarget
    caps: PlatformCaps
    hint: str = ""  # 仅给本轮 system prompt 的旁注，不写进用户原文
    auto_reply: bool = False  # 自动接话（非被动回复）时置 True
    speaker_kind: str = "human"
    mentions: tuple[str, ...] | None = None
    reply_to: str | None = None
    observed_at: datetime | None = None
    trigger_message_id: str | None = None  # 空 @ 回捞时保留实际触发事件

    @property
    def is_group(self) -> bool:
        return self.group_key is not None

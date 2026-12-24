"""一次截图请求的收块与校验。图片只在内存里。"""

from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qq_bot.pc.protocol import MAX_SHOT_CHUNK_BYTES, MAX_SHOT_CHUNKS

if TYPE_CHECKING:
    from qq_bot.pc.protocol import ShotData

_JPEG_MAGIC = b"\xff\xd8\xff"
_BAD_DATA = "电脑发来的截图数据不对"


@dataclass(frozen=True)
class ShotRefused:
    """没拿到图的原因，给用户看。"""

    message: str


# None 表示连接没了，不会再有回应
ShotOutcome = bytes | ShotRefused | None


class PendingShot:
    """一个在等待中的请求。结束（成功、失败、放弃）后缓冲立即清空。"""

    def __init__(self, request_id: str) -> None:
        self.request_id = request_id
        self.waiter: asyncio.Future[ShotOutcome] = (
            asyncio.get_running_loop().create_future()
        )
        self._buffer = bytearray()
        self._next = 0
        self._total: int | None = None

    def finish(self, outcome: ShotOutcome) -> None:
        self._buffer = bytearray()
        if not self.waiter.done():
            self.waiter.set_result(outcome)

    def take(self, chunk: ShotData) -> bool:
        """收一块。True 表示是预期内的块；违规的块让整个请求失败。"""
        if chunk.request_id != self.request_id or self.waiter.done():
            return False
        data = self._decode(chunk)
        if data is None:
            self.finish(ShotRefused(_BAD_DATA))
            return False
        self._total = chunk.total
        self._next += 1
        # 块数和单块大小都有上限，整图因此不超过 MAX_SHOT_BYTES
        self._buffer += data
        if self._next == chunk.total:
            image = bytes(self._buffer)
            valid = image.startswith(_JPEG_MAGIC)
            self.finish(image if valid else ShotRefused(_BAD_DATA))
        return True

    def _decode(self, chunk: ShotData) -> bytes | None:
        total = chunk.total if self._total is None else self._total
        if (
            not 1 <= chunk.total <= MAX_SHOT_CHUNKS
            or chunk.total != total
            or chunk.index != self._next
        ):
            return None
        try:
            data = base64.b64decode(chunk.data, validate=True)
        except ValueError:
            return None
        return data if 0 < len(data) <= MAX_SHOT_CHUNK_BYTES else None

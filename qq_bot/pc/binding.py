"""绑定码的签发与消费（只在内存，重启后重新获取）、绑定串编码。"""

from __future__ import annotations

import base64
import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from qq_bot.pc.protocol import BIND_PREFIX, BindPayload

if TYPE_CHECKING:
    from collections.abc import Callable

CODE_TTL = timedelta(minutes=10)
_CODE_BYTES = 16


@dataclass(frozen=True)
class Owner:
    """电脑的主人。openid 按 AppID 隔离，所以必须带 bot_id。"""

    bot_id: str
    user_openid: str


@dataclass(frozen=True)
class BindTicket:
    owner: Owner
    origin_msg_id: str
    expires_at: datetime


def hash_secret(secret: str) -> str:
    """绑定码和设备令牌只以 sha256 保存和比较。"""
    return hashlib.sha256(secret.encode("utf-8", "replace")).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class BindingCodes:
    """一次性绑定码；每个用户同时只有一个有效。"""

    def __init__(self, clock: Callable[[], datetime] = _utc_now) -> None:
        self._clock = clock
        self._tickets: dict[str, BindTicket] = {}

    def issue(self, owner: Owner, origin_msg_id: str) -> str:
        now = self._clock()
        self._tickets = {
            key: ticket
            for key, ticket in self._tickets.items()
            if ticket.owner != owner and ticket.expires_at > now
        }
        code = secrets.token_urlsafe(_CODE_BYTES)
        self._tickets[hash_secret(code)] = BindTicket(
            owner, origin_msg_id, now + CODE_TTL
        )
        return code

    def consume(self, code: str) -> BindTicket | None:
        ticket = self._tickets.pop(hash_secret(code), None)
        if ticket is None or ticket.expires_at <= self._clock():
            return None
        return ticket


def encode_bind_string(address: str, fingerprint: str, code: str) -> str:
    """整体编码，避免消息里出现明文 IP 和端口。"""
    payload = BindPayload(a=address, f=fingerprint, c=code).model_dump_json()
    encoded = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
    return BIND_PREFIX + encoded.rstrip("=")

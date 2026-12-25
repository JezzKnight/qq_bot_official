"""绑定身份、配对码与猜码限制（只在内存，重启后重新取码）。"""

from __future__ import annotations

import hashlib
import secrets
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from qq_bot.pc.protocol import (
    PAIR_CODE_ALPHABET,
    PAIR_CODE_LENGTH,
    TAIL_LENGTH,
    BindingKind,
)

if TYPE_CHECKING:
    from collections.abc import Callable

# 配对码有效期与待确认时限
PAIR_CODE_TTL = timedelta(minutes=5)
CONFIRM_TTL = timedelta(minutes=2)
# 每个身份在窗口内猜错这么多次后，锁定一段时间
GUESS_LIMIT = 5
GUESS_WINDOW = timedelta(minutes=10)
GUESS_LOCKOUT = timedelta(minutes=10)


@dataclass(frozen=True)
class Identity:
    """归属键。三个字段全等才是同一身份。

    只从平台事件取值。openid 按 AppID 隔离，所以必须带 bot_id。
    """

    bot_id: str
    group_openid: str  # 空串 = 私聊。不给默认值，漏传在类型检查时就报错
    openid: str

    @property
    def is_complete(self) -> bool:
        """False 时必须直接拒绝：取不到 openid 的人不能合成同一个身份。"""
        return bool(self.bot_id and self.openid)

    @property
    def kind(self) -> BindingKind:
        return BindingKind.GROUP if self.group_openid else BindingKind.PRIVATE

    @property
    def tail(self) -> str:
        """只用于显示和核对，不参与任何判断。"""
        return self.openid[-TAIL_LENGTH:]

    @property
    def group_tail(self) -> str | None:
        return self.group_openid[-TAIL_LENGTH:] or None


@dataclass(frozen=True)
class PairTicket:
    """谁、用哪条消息来绑定。"""

    identity: Identity
    origin_msg_id: str


def hash_secret(secret: str) -> str:
    """配对码和设备令牌只以 sha256 保存和比较。"""
    return hashlib.sha256(secret.encode("utf-8", "replace")).hexdigest()


def new_pair_code() -> str:
    return "".join(secrets.choice(PAIR_CODE_ALPHABET) for _ in range(PAIR_CODE_LENGTH))


def normalize_pair_code(text: str) -> str:
    """用户输入的写法归一：去掉空白和 ``-``，转大写。"""
    return "".join(text.split()).replace("-", "").upper()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class GuessLimiter:
    """按身份限制猜配对码。锁定期间调用方不查码。"""

    def __init__(self, clock: Callable[[], datetime] = _utc_now) -> None:
        self._clock = clock
        self._failures: dict[Identity, deque[datetime]] = {}
        self._locked_until: dict[Identity, datetime] = {}

    def blocked(self, identity: Identity) -> bool:
        until = self._locked_until.get(identity)
        return until is not None and self._clock() < until

    def failed(self, identity: Identity) -> None:
        """记一次错误的配对码。"""
        now = self._clock()
        self._prune(now)
        times = self._failures.setdefault(identity, deque())
        times.append(now)
        if len(times) >= GUESS_LIMIT:
            self._locked_until[identity] = now + GUESS_LOCKOUT
            del self._failures[identity]

    def _prune(self, now: datetime) -> None:
        self._locked_until = {
            key: until for key, until in self._locked_until.items() if until > now
        }
        for key, times in list(self._failures.items()):
            while times and now - times[0] >= GUESS_WINDOW:
                times.popleft()
            if not times:
                del self._failures[key]

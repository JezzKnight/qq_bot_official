"""连接服务的准入限制：未鉴权连接的闸门、滑动窗口限速、登记计数。"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING

from websockets.asyncio.server import ServerConnection

if TYPE_CHECKING:
    import asyncio

_REGISTER_WINDOW = 3600.0


class RateLimit:
    """滑动窗口内最多 ``limit`` 次；被拒绝的不计数。"""

    def __init__(self, limit: int, window: float) -> None:
        self._limit = limit
        self._window = window
        self._times: deque[float] = deque()

    def allow(self, now: float) -> bool:
        if self.full(now):
            return False
        self.hit(now)
        return True

    def full(self, now: float) -> bool:
        self._expire(now)
        return len(self._times) >= self._limit

    def hit(self, now: float) -> None:
        self._times.append(now)

    def retry_after(self, now: float) -> float:
        """还要等几秒才有空位。"""
        if not self.full(now):
            return 0.0
        return self._window - (now - self._times[0]) if self._times else self._window

    def empty(self, now: float) -> bool:
        self._expire(now)
        return not self._times

    def _expire(self, now: float) -> None:
        while self._times and now - self._times[0] >= self._window:
            self._times.popleft()


class RegisterLimit:
    """匿名登记：每来源 IP 和全局各有每小时上限。"""

    def __init__(self, per_ip: int, total: int) -> None:
        self._per_ip = per_ip
        self._total = RateLimit(total, _REGISTER_WINDOW)
        self._by_ip: dict[str, RateLimit] = {}

    def allow(self, ip: str, now: float) -> bool:
        # 只有放行的才记账，条目数因此受全局上限约束
        self._by_ip = {k: v for k, v in self._by_ip.items() if not v.empty(now)}
        mine = self._by_ip.get(ip) or RateLimit(self._per_ip, _REGISTER_WINDOW)
        if self._total.full(now) or mine.full(now):
            return False
        self._total.hit(now)
        mine.hit(now)
        self._by_ip[ip] = mine
        return True


@dataclass(frozen=True)
class _Unauthenticated:
    ip: str
    accepted_at: float


class Gate:
    """未鉴权连接的计数与时限起点。"""

    def __init__(self, total: int, per_ip: int) -> None:
        self._total = total
        self._per_ip = per_ip
        self._pending: dict[ServerConnection, _Unauthenticated] = {}

    def enter(self, ws: ServerConnection, ip: str) -> bool:
        same_ip = sum(1 for entry in self._pending.values() if entry.ip == ip)
        if len(self._pending) >= self._total or same_ip >= self._per_ip:
            return False
        self._pending[ws] = _Unauthenticated(ip, ws.loop.time())
        return True

    def accepted_at(self, ws: ServerConnection) -> float | None:
        entry = self._pending.get(ws)
        return None if entry is None else entry.accepted_at

    def ip(self, ws: ServerConnection) -> str:
        entry = self._pending.get(ws)
        return "" if entry is None else entry.ip

    def leave(self, ws: ServerConnection) -> None:
        self._pending.pop(ws, None)

    def connections(self) -> list[ServerConnection]:
        return list(self._pending)


def gated_connection_class(gate: Gate) -> type[ServerConnection]:
    # connection_made 在 TLS 握手完成后、读 HTTP 请求前调用，
    # 这里计数才能把迟迟不发请求的连接也算进上限
    class _GatedConnection(ServerConnection):
        def connection_made(self, transport: asyncio.BaseTransport) -> None:
            super().connection_made(transport)
            peer = transport.get_extra_info("peername")
            if not gate.enter(self, str(peer[0]) if peer else ""):
                self.transport.abort()

        def connection_lost(self, exc: Exception | None) -> None:
            gate.leave(self)
            super().connection_lost(exc)

    return _GatedConnection

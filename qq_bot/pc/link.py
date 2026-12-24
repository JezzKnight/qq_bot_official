"""电脑连接服务：TLS WebSocket、鉴权、在线会话、下发与接收。

并发约定（全部在同一个事件循环里）：

- ``_current`` 每台设备只有一个当前会话，新连接鉴权成功就替换旧的。
- 会话处理消息时，每次 ``await`` 之后若要改共享状态，先确认自己仍是当前会话。
- 日志只记设备号和异常类型名：异常文字和消息内容可能带令牌或绑定码。
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import ssl
import time
from collections import deque
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Protocol

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.protocol import State

from qq_bot.pc import store
from qq_bot.pc.binding import hash_secret
from qq_bot.pc.protocol import (
    LINK_PATH,
    MAX_FRAME_BYTES,
    SUPPORTED_PROTOCOLS,
    Auth,
    Bind,
    Bound,
    CloseCode,
    ErrorMessage,
    Event,
    JobAck,
    JobUpdate,
    ProgramInfo,
    Programs,
    ProtocolError,
    Ready,
    Run,
    RunResult,
    ShotData,
    ShotError,
    Stop,
    Sync,
    Unbound,
    UnknownMessage,
    parse_client_message,
)
from qq_bot.pc.shot import PendingShot, ShotRefused

if TYPE_CHECKING:
    from collections.abc import Coroutine

    import asyncpg
    from websockets.http11 import Request, Response

    from qq_bot.pc.binding import BindingCodes, BindTicket
    from qq_bot.pc.cert import ServerIdentity
    from qq_bot.pc.config import PcConfig
    from qq_bot.pc.protocol import ClientMessage, JobReport, ServerMessage, Shot

logger = logging.getLogger(__name__)
# websockets 在 DEBUG 级别会打印每一帧（含令牌），所以单独的 logger 固定到 WARNING
_ws_logger = logging.getLogger(f"{__name__}.ws")
_ws_logger.setLevel(logging.WARNING)

_RATE_WINDOW = 60.0
_OWNER_HINT_LENGTH = 6
# 截图等待上限；截图请求的有效期与之相同，客户端过期后不再回传
SHOT_TIMEOUT_SECONDS = 20.0
_TOKEN_BYTES = 32
_LOGGED_TYPE_LENGTH = 32


class DeviceOffline(Exception):  # noqa: N818
    """设备不在线，消息没有发出。"""


class DeviceTimeout(Exception):  # noqa: N818
    """消息可能已经发出，但没有等到回应（超时或连接中断）。"""


class ShotBusy(Exception):  # noqa: N818
    """这台设备已经有一个截图请求在等。"""


class ShotFailed(Exception):  # noqa: N818
    """没拿到可用的截图；``message`` 给用户看，可能为空。"""

    def __init__(self, message: str) -> None:
        super().__init__("截图失败")
        self.message = message


@dataclass(frozen=True)
class LinkLimits:
    auth_timeout: float = 10.0
    run_timeout: float = 10.0
    handle_timeout: float = 10.0
    shot_timeout: float = SHOT_TIMEOUT_SECONDS
    close_timeout: float = 5.0
    pending_total: int = 20
    pending_per_ip: int = 5
    sessions: int = 200
    messages_per_minute: int = 120
    # 要大于 store.LOST_GRACE_SECONDS：对账时放过的新任务到这时再查一次
    recheck_delay: float = 35.0


@dataclass(frozen=True)
class SessionView:
    programs: tuple[ProgramInfo, ...]
    connected_at: float  # Unix 秒
    screenshot: bool = False


class LinkEvents(Protocol):
    """连接服务向上层通知。回调在独立任务里执行，可以慢，关闭时会被取消。"""

    async def job_finished(self, job: store.Job) -> None:
        """任务刚进入终态（库里已是 ``notify_state=pending``），每个任务一次。"""
        ...

    async def device_bound(self, device: store.Device, ticket: BindTicket) -> None:
        """绑定成功，客户端已收到令牌。"""
        ...


class _Session:
    """一条已鉴权的连接。"""

    def __init__(self, ws: ServerConnection, device_id: int) -> None:
        self.ws = ws
        self.device_id = device_id
        self.connected_at = time.time()
        self.programs: tuple[ProgramInfo, ...] = ()
        self.synced = False
        self.screenshot = False
        self.shot: PendingShot | None = None
        # None 表示连接没了，不会再有回应
        self.waiters: dict[str, asyncio.Future[RunResult | None]] = {}

    def retire(self) -> None:
        """不再是当前会话：放走所有等待者。可重复调用。"""
        for waiter in self.waiters.values():
            if not waiter.done():
                waiter.set_result(None)
        self.waiters.clear()
        if self.shot is not None:
            self.shot.finish(None)
            self.shot = None


class _RateLimit:
    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._times: deque[float] = deque()

    def allow(self, now: float) -> bool:
        while self._times and now - self._times[0] >= _RATE_WINDOW:
            self._times.popleft()
        if len(self._times) >= self._limit:
            return False
        self._times.append(now)
        return True


@dataclass(frozen=True)
class _Pending:
    ip: str
    accepted_at: float


class _Gate:
    """未鉴权连接的计数与时限起点。"""

    def __init__(self, limits: LinkLimits) -> None:
        self._limits = limits
        self._pending: dict[ServerConnection, _Pending] = {}

    def enter(self, ws: ServerConnection, ip: str) -> bool:
        same_ip = sum(1 for entry in self._pending.values() if entry.ip == ip)
        if (
            len(self._pending) >= self._limits.pending_total
            or same_ip >= self._limits.pending_per_ip
        ):
            return False
        self._pending[ws] = _Pending(ip, ws.loop.time())
        return True

    def accepted_at(self, ws: ServerConnection) -> float | None:
        entry = self._pending.get(ws)
        return None if entry is None else entry.accepted_at

    def leave(self, ws: ServerConnection) -> None:
        self._pending.pop(ws, None)

    def connections(self) -> list[ServerConnection]:
        return list(self._pending)


def _connection_class(gate: _Gate) -> type[ServerConnection]:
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


def _check_request(ws: ServerConnection, request: Request) -> Response | None:
    if request.path != LINK_PATH:
        return ws.respond(HTTPStatus.NOT_FOUND, "not found\n")
    # 浏览器发起的连接一定带 Origin
    if "Origin" in request.headers:
        return ws.respond(HTTPStatus.FORBIDDEN, "forbidden\n")
    return None


def _parse(raw: str | bytes) -> ClientMessage | UnknownMessage:
    if not isinstance(raw, str):
        msg = "只接受文本帧"
        raise ProtocolError(msg)
    message = parse_client_message(raw)
    if isinstance(message, UnknownMessage):
        logger.info("忽略未知消息类型 %r", message.type[:_LOGGED_TYPE_LENGTH])
    return message


def _storable(text: str) -> bool:
    """任务号来自客户端；含 NUL 或孤立代理项的串查库会出错。"""
    if "\x00" in text:
        return False
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


async def _send(ws: ServerConnection, message: ServerMessage) -> None:
    await ws.send(message.model_dump_json())


class PcLink:
    def __init__(  # noqa: PLR0913, PLR0917
        self,
        config: PcConfig,
        identity: ServerIdentity,
        pool: asyncpg.Pool,
        codes: BindingCodes,
        events: LinkEvents,
        limits: LinkLimits | None = None,
    ) -> None:
        self._config = config
        self._identity = identity
        self._pool = pool
        self._codes = codes
        self._events = events
        self._limits = limits or LinkLimits()
        self._gate = _Gate(self._limits)
        self._server: Server | None = None
        self._current: dict[int, _Session] = {}
        # drop() 时递增，作废正在途中的鉴权结果
        self._revocations: dict[int, int] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    # ── 生命周期 ──────────────────────────────────────────

    async def start(self) -> None:
        """开始监听。端口被占、证书读不了时抛异常，由调用方记日志。"""
        if self._server is not None:
            return
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(self._identity.cert_path, self._identity.key_path)
        self._server = await serve(
            self._handle,
            self._config.listen_host,
            self._config.listen_port,
            ssl=context,
            create_connection=_connection_class(self._gate),
            process_request=_check_request,
            server_header=None,
            compression=None,
            max_size=MAX_FRAME_BYTES,
            max_queue=4,
            open_timeout=self._limits.auth_timeout,
            close_timeout=self._limits.close_timeout,
            ping_interval=20,
            ping_timeout=20,
            logger=_ws_logger,
        )
        logger.info(
            "电脑连接服务已启动 端口 %d 指纹 %s", self.port, self._identity.fingerprint
        )

    @property
    def port(self) -> int:
        """实际监听端口；只在 ``start`` 之后可用。"""
        if self._server is None:
            msg = "电脑连接服务没有启动"
            raise RuntimeError(msg)
        return self._server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        server = self._server
        if server is None:
            return
        self._server = None
        # 还没鉴权的直接掐断，不等它们超时
        for ws in self._gate.connections():
            ws.transport.abort()
        server.close()
        await server.wait_closed()
        for session in self._current.values():
            session.retire()
        self._current.clear()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ── 对上层的接口 ──────────────────────────────────────

    def session(self, device_id: int) -> SessionView | None:
        """None 表示离线（含已连接但还没 ``sync``）。"""
        session = self._online(device_id)
        if session is None:
            return None
        return SessionView(session.programs, session.connected_at, session.screenshot)

    async def run(self, device_id: int, message: Run) -> RunResult:
        """下发并等客户端应答。拒绝时任务已在库里标为 ``rejected``。"""
        session = self._online(device_id)
        if session is None:
            raise DeviceOffline
        waiter: asyncio.Future[RunResult | None] = (
            asyncio.get_running_loop().create_future()
        )
        session.waiters[message.job_id] = waiter

        async def exchange() -> RunResult | None:
            await _send(session.ws, message)
            return await waiter

        try:
            result = await asyncio.wait_for(exchange(), self._limits.run_timeout)
        except (asyncio.TimeoutError, ConnectionClosed):
            raise DeviceTimeout from None
        finally:
            session.waiters.pop(message.job_id, None)
        if result is None:
            raise DeviceTimeout
        return result

    async def shot(self, device_id: int, message: Shot) -> bytes:
        """要一张截图，返回 JPEG。图片只在内存里。"""
        session = self._online(device_id)
        if session is None:
            raise DeviceOffline
        if session.shot is not None:
            raise ShotBusy
        pending = session.shot = PendingShot(message.request_id)

        async def exchange() -> bytes | ShotRefused | None:
            await _send(session.ws, message)
            return await pending.waiter

        try:
            outcome = await asyncio.wait_for(exchange(), self._limits.shot_timeout)
        except (asyncio.TimeoutError, ConnectionClosed):
            raise DeviceTimeout from None
        finally:
            # 超时和调用方被取消时也要释放缓冲
            pending.finish(None)
            if session.shot is pending:
                session.shot = None
        if outcome is None:
            raise DeviceTimeout
        if isinstance(outcome, ShotRefused):
            raise ShotFailed(outcome.message)
        return outcome

    async def stop(self, device_id: int, job_id: str) -> None:
        session = self._online(device_id)
        if session is None:
            raise DeviceOffline
        try:
            await asyncio.wait_for(
                _send(session.ws, Stop(job_id=job_id)), self._limits.handle_timeout
            )
        except ConnectionClosed:
            raise DeviceOffline from None
        except asyncio.TimeoutError:
            raise DeviceTimeout from None

    async def drop(self, device_id: int, *, unbound: bool) -> None:
        """断开设备。``unbound`` 时先告诉客户端删除凭证。

        要在库里删除设备或换掉令牌之后调用。
        """
        self._revocations[device_id] = self._revocations.get(device_id, 0) + 1
        session = self._current.pop(device_id, None)
        if session is None:
            return
        session.retire()
        code = int(CloseCode.UNAUTHORIZED)
        if unbound:
            code = 1000
            try:
                await asyncio.wait_for(
                    _send(session.ws, Unbound()), self._limits.close_timeout
                )
            except (asyncio.TimeoutError, ConnectionClosed):
                logger.info("设备 %d 没有收到解绑通知", device_id)
        await session.ws.close(code)

    # ── 连接处理 ──────────────────────────────────────────

    def _online(self, device_id: int) -> _Session | None:
        session = self._current.get(device_id)
        if session is None or not session.synced or session.ws.state is not State.OPEN:
            return None
        return session

    def _is_current(self, session: _Session) -> bool:
        return self._current.get(session.device_id) is session

    async def _handle(self, ws: ServerConnection) -> None:
        code = CloseCode.BAD_MESSAGE
        try:
            await self._converse(ws)
        except ConnectionClosed:
            return
        except ProtocolError as error:
            logger.warning("连接发来不合法的消息: %s", error)
        except Exception as error:  # noqa: BLE001
            # 数据库故障、处理超时等都算暂不可用，绝不能让客户端以为令牌失效
            logger.error("连接处理失败: %s", type(error).__name__)  # noqa: TRY400
            code = CloseCode.UNAVAILABLE
        else:
            return
        await ws.close(code)

    async def _converse(self, ws: ServerConnection) -> None:
        accepted_at = self._gate.accepted_at(ws)
        if accepted_at is None:
            return
        rate = _RateLimit(self._limits.messages_per_minute)
        first = await self._first_message(
            ws, accepted_at + self._limits.auth_timeout, rate
        )
        if first is None:
            return
        if first.protocol not in SUPPORTED_PROTOCOLS:
            await self._refuse(
                ws,
                CloseCode.UNSUPPORTED_PROTOCOL,
                "unsupported_protocol",
                "协议版本不支持 请升级客户端",
            )
            return
        if isinstance(first, Bind):
            await self._bind(ws, first)
            return
        session = await self._authenticate(ws, first)
        if session is None:
            return
        try:
            await self._receive(session, rate)
        finally:
            await self._leave(session)

    async def _first_message(
        self, ws: ServerConnection, deadline: float, rate: _RateLimit
    ) -> Auth | Bind | None:
        """读到 ``auth`` 或 ``bind`` 为止；返回 None 表示连接已按规则关闭。"""
        while True:
            try:
                raw = await asyncio.wait_for(
                    ws.recv(), max(deadline - ws.loop.time(), 0)
                )
            except asyncio.TimeoutError:
                await ws.close(CloseCode.BAD_MESSAGE, "auth timeout")
                return None
            if not rate.allow(ws.loop.time()):
                await ws.close(CloseCode.TOO_MANY)
                return None
            message = _parse(raw)
            if isinstance(message, Auth | Bind):
                return message
            if not isinstance(message, UnknownMessage):
                msg = f"鉴权前收到 {message.type}"
                raise ProtocolError(msg)

    async def _refuse(
        self, ws: ServerConnection, close: CloseCode, code: str, text: str
    ) -> None:
        await asyncio.wait_for(
            _send(ws, ErrorMessage(code=code, message=text)),
            self._limits.handle_timeout,
        )
        await ws.close(close)

    async def _bind(self, ws: ServerConnection, message: Bind) -> None:
        """绑定只换取令牌：回 ``bound`` 后关闭，客户端再用 ``auth`` 连接。"""
        ticket = self._codes.consume(message.code)
        if ticket is None:
            await self._refuse(
                ws, CloseCode.UNAUTHORIZED, "bad_code", "绑定码无效或已过期"
            )
            return
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        try:
            device = await asyncio.wait_for(
                store.bind_device(
                    self._pool, ticket.owner, message.name, hash_secret(token)
                ),
                self._limits.handle_timeout,
            )
        except store.DeviceLimitError:
            await self._refuse(
                ws,
                CloseCode.UNAUTHORIZED,
                "device_limit",
                f"最多绑 {store.MAX_DEVICES} 台 先解绑一台",
            )
            return
        # 同名重绑：旧令牌已失效，旧连接要断开
        await self.drop(device.id, unbound=False)
        await asyncio.wait_for(
            _send(
                ws,
                Bound(
                    device_id=device.id,
                    token=token,
                    name=device.name,
                    owner_hint=ticket.owner.user_openid[-_OWNER_HINT_LENGTH:],
                ),
            ),
            self._limits.handle_timeout,
        )
        logger.info("设备 %d 绑定成功", device.id)
        self._spawn(self._events.device_bound(device, ticket))
        self._gate.leave(ws)
        await ws.close()

    async def _authenticate(
        self, ws: ServerConnection, message: Auth
    ) -> _Session | None:
        generation = self._revocations.get(message.device_id, 0)
        device = await asyncio.wait_for(
            store.authenticate(
                self._pool, message.device_id, hash_secret(message.token)
            ),
            self._limits.handle_timeout,
        )
        if device is None or self._revocations.get(message.device_id, 0) != generation:
            await self._refuse(
                ws, CloseCode.UNAUTHORIZED, "unauthorized", "令牌无效 请重新绑定"
            )
            return None
        # 从这里到写入 _current 不能有 await
        # 查库期间就断了的连接，不能把还活着的旧会话顶掉
        if ws.state is not State.OPEN:
            return None
        previous = self._current.get(device.id)
        if previous is None and len(self._current) >= self._limits.sessions:
            await ws.close(CloseCode.TOO_MANY)
            return None
        session = _Session(ws, device.id)
        self._current[device.id] = session
        self._gate.leave(ws)
        if previous is not None:
            previous.retire()
            self._spawn(previous.ws.close(CloseCode.REPLACED))
        try:
            await asyncio.wait_for(
                _send(ws, Ready(server_time=time.time(), name=device.name)),
                self._limits.handle_timeout,
            )
        except BaseException:
            await self._leave(session)
            raise
        logger.info("设备 %d 已连接", device.id)
        return session

    async def _leave(self, session: _Session) -> None:
        """连接结束。已被替换或解绑的旧会话什么都不动。"""
        session.retire()
        if not self._is_current(session):
            return
        del self._current[session.device_id]
        logger.info("设备 %d 已断开", session.device_id)
        try:
            await asyncio.wait_for(
                store.touch_device(self._pool, session.device_id),
                self._limits.handle_timeout,
            )
        except Exception as error:  # noqa: BLE001
            logger.warning("记录最后在线时间失败: %s", type(error).__name__)

    async def _receive(self, session: _Session, rate: _RateLimit) -> None:
        while True:
            raw = await session.ws.recv()
            if not self._is_current(session):
                # 现在返回会以 1000 关闭，可能抢在替换方或 drop 给的关闭码之前
                await session.ws.wait_closed()
                return
            message = _parse(raw)
            # 正在等的截图块不占消息配额；其余的块照常计数后丢弃
            if (
                isinstance(message, ShotData)
                and session.shot is not None
                and session.shot.take(message)
            ):
                continue
            if not rate.allow(session.ws.loop.time()):
                await session.ws.close(CloseCode.TOO_MANY)
                return
            await asyncio.wait_for(
                self._dispatch(session, message), self._limits.handle_timeout
            )

    async def _dispatch(
        self, session: _Session, message: ClientMessage | UnknownMessage
    ) -> None:
        if isinstance(message, Sync):
            await self._sync(session, message)
        elif isinstance(message, Programs):
            session.programs = tuple(message.programs)
            session.screenshot = message.screenshot
        elif isinstance(message, JobUpdate):
            await self._report(session, message.job)
        elif isinstance(message, RunResult):
            await self._run_result(session, message)
        elif isinstance(message, ShotError):
            pending = session.shot
            if pending is not None and pending.request_id == message.request_id:
                pending.finish(ShotRefused(message.message))
        elif isinstance(message, Event):
            logger.info("设备 %d 发来事件，当前版本丢弃", session.device_id)
        elif isinstance(message, Auth | Bind):
            msg = f"鉴权后收到 {message.type}"
            raise ProtocolError(msg)

    async def _sync(self, session: _Session, message: Sync) -> None:
        session.programs = tuple(message.programs)
        session.screenshot = message.screenshot
        for report in message.jobs:
            if not self._is_current(session):
                return
            await self._report(session, report)
        if not self._is_current(session):
            return
        known = {r.job_id for r in message.jobs if _storable(r.job_id)}
        synced_at = session.ws.loop.time()
        for job in await store.close_missing_jobs(self._pool, session.device_id, known):
            self._spawn(self._events.job_finished(job))
        # 对账完才算在线，下发不会和补报交叉
        session.synced = True
        self._spawn(self._recheck(session, known, synced_at))

    async def _recheck(
        self, session: _Session, known: set[str], synced_at: float
    ) -> None:
        """对账时因宽限放过的任务：``run`` 写进了已断的连接，客户端又很快重连。

        只处理早于本次 ``sync`` 创建的；之后下发的走的是当前会话。
        """
        await asyncio.sleep(self._limits.recheck_delay)
        if not self._is_current(session):
            return
        jobs = await asyncio.wait_for(
            store.close_unstarted_jobs(
                self._pool,
                session.device_id,
                known,
                session.ws.loop.time() - synced_at,
            ),
            self._limits.handle_timeout,
        )
        for job in jobs:
            self._spawn(self._events.job_finished(job))

    async def _report(self, session: _Session, report: JobReport) -> None:
        if report.attachments:
            logger.info("设备 %d 上报了附件，当前版本忽略", session.device_id)
        job = None
        if _storable(report.job_id):
            job = await store.apply_report(self._pool, session.device_id, report)
        # 先安排回报：之后发确认失败时，这个任务不会再从 apply_report 返回
        if job is not None and job.state.is_terminal:
            self._spawn(self._events.job_finished(job))
        # 终态一律确认（旧序号、别人的任务号也一样），回应里不含任何库内信息
        if report.state.is_terminal:
            await _send(session.ws, JobAck(job_id=report.job_id, seq=report.seq))

    async def _run_result(self, session: _Session, result: RunResult) -> None:
        # 超时之后才到的拒绝也要落库；reject_job 只改本设备的 pending 任务
        if not result.accepted and _storable(result.job_id):
            await store.reject_job(
                self._pool, session.device_id, result.job_id, result.message
            )
        waiter = session.waiters.get(result.job_id)
        if waiter is not None and not waiter.done():
            waiter.set_result(result)

    # ── 后台任务 ──────────────────────────────────────────

    def _spawn(self, work: Coroutine[None, None, None]) -> None:
        async def guarded() -> None:
            try:
                await work
            except Exception as error:  # noqa: BLE001
                logger.error("连接服务的后台任务失败: %s", type(error).__name__)  # noqa: TRY400

        task = asyncio.create_task(guarded())
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        # 任务还没开始就被取消时，里层协程没人 await，这里收掉
        task.add_done_callback(lambda _: work.close())

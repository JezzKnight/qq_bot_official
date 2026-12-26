"""电脑连接服务：TLS WebSocket、登记与鉴权、在线会话、配对、下发与接收。

并发约定（全部在同一个事件循环里）：

- ``_current`` 每台设备只有一个当前会话，新连接鉴权成功就替换旧的。
- 会话处理消息时，每次 ``await`` 之后若要改共享状态，先确认自己仍是当前会话。
- 每台设备一把锁，保护“读写 pc_bindings + 会话里的绑定集合 + 下发 bindings”。
- 下发只经 ``run`` / ``stop`` / ``shot`` / ``answer``：只接收 ``Binding``，写帧前
  同步核对它仍然有效。唯一例外是服务端自己答的 ``undeliverable``，只发给提问
  的那条连接，不产生任何权限。
- 待回答的询问在 ``ApprovalBook`` 里，断线、解绑、任务结束、停止时作废。
- 消费配对码、替换配对状态都在没有 ``await`` 的一段里完成。
- 写库超时、取消或出错时结果不明（可能已经提交），在独立任务里持设备锁
  重读库，让内存和通知以库为准。
- 日志只记设备号和异常类型名：异常文字和消息内容可能带令牌或配对码。
"""

from __future__ import annotations

import asyncio
import logging
import math
import secrets
import ssl
import time
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from http import HTTPStatus
from typing import TYPE_CHECKING, Protocol

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.protocol import State

from qq_bot.pc import store
from qq_bot.pc.admission import Gate, RateLimit, RegisterLimit, gated_connection_class
from qq_bot.pc.approval import ApprovalBook
from qq_bot.pc.binding import (
    CONFIRM_TTL,
    PAIR_CODE_TTL,
    GuessLimiter,
    PairTicket,
    hash_secret,
    new_pair_code,
    normalize_pair_code,
)
from qq_bot.pc.protocol import (
    BUSY_CODE,
    LINK_PATH,
    MAX_BINDINGS,
    MAX_FRAME_BYTES,
    REGISTER_LIMITED,
    SUPPORTED_PROTOCOLS,
    ApprovalCancel,
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResult,
    Auth,
    BindConfirm,
    BindingInfo,
    BindingKind,
    Bindings,
    BindPending,
    BindResult,
    CloseCode,
    ErrorMessage,
    Event,
    JobAck,
    JobUpdate,
    PairCode,
    PairRefused,
    PairRequest,
    ProgramInfo,
    Programs,
    ProtocolError,
    Ready,
    Register,
    Registered,
    Run,
    RunResult,
    ShotData,
    ShotError,
    Source,
    Stop,
    Sync,
    Unbind,
    UnknownMessage,
    encode_server_string,
    parse_client_message,
)
from qq_bot.pc.shot import PendingShot, ShotRefused

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    import asyncpg
    from websockets.http11 import Request, Response

    from qq_bot.pc.approval import PendingApproval
    from qq_bot.pc.binding import Identity
    from qq_bot.pc.cert import ServerIdentity
    from qq_bot.pc.config import PcConfig
    from qq_bot.pc.protocol import ClientMessage, JobReport, ServerMessage, Shot

logger = logging.getLogger(__name__)
# websockets 在 DEBUG 级别会打印每一帧（含令牌），所以单独的 logger 固定到 WARNING
_ws_logger = logging.getLogger(f"{__name__}.ws")
_ws_logger.setLevel(logging.WARNING)

_MESSAGE_WINDOW = 60.0
_AUTH_WINDOW = 60.0
# 截图等待上限；截图请求的有效期与之相同，客户端过期后不再回传
SHOT_TIMEOUT_SECONDS = 20.0
# 没有绑定又这么久没露面的设备会被删掉
UNBOUND_RETENTION = timedelta(days=7)
_TOKEN_BYTES = 32
_REQUEST_ID_BYTES = 16
_LOGGED_TYPE_LENGTH = 32

_REFUSAL_TEXT = {
    store.BindRefusal.DEVICE_LIMIT: "对方绑定的电脑已满",
    store.BindRefusal.BINDING_LIMIT: "这台电脑的绑定已满",
    store.BindRefusal.SAME_NAME: "对方已有同名的电脑",
    store.BindRefusal.ALREADY_BOUND: "已经绑过了",
}
_EXPIRED_TEXT = "没等到确认 这次绑定作废"
_VOIDED_TEXT = "这次绑定作废"
# 别的身份的任务细节不能落到这个身份的记录里，客户端的原文一律换掉
_BUSY_TEXT = "正在执行其他任务"


class DeviceOffline(Exception):  # noqa: N818
    """设备不在线，消息没有发出。"""


class DeviceTimeout(Exception):  # noqa: N818
    """消息可能已经发出，但没有等到回应（超时或连接中断）。"""


class ShotBusy(Exception):  # noqa: N818
    """这台设备已经有一个截图请求在等。"""


class BindingRevoked(Exception):  # noqa: N818
    """绑定已经解除；如果帧已经发出，电脑可能已经照做。"""


class ForeignJob(Exception):  # noqa: N818
    """要停的任务不是这个绑定发起的。"""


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
    # 有绑定和没绑定的会话分开计数，匿名连接挤不掉已绑定的电脑
    sessions: int = 200
    unbound_sessions: int = 40
    unbound_per_ip: int = 5
    messages_per_minute: int = 120
    auth_per_device: int = 10  # 每分钟鉴权成功次数
    register_per_ip: int = 10  # 每小时
    register_total: int = 60  # 每小时
    pair_requests: int = 10  # 每会话，pair_window 秒内
    pair_window: float = 600.0
    pair_code_ttl: float = PAIR_CODE_TTL.total_seconds()
    confirm_ttl: float = CONFIRM_TTL.total_seconds()
    # 要大于 store.LOST_GRACE_SECONDS：对账时放过的新任务到这时再查一次
    recheck_delay: float = 35.0


@dataclass(frozen=True)
class SessionView:
    programs: tuple[ProgramInfo, ...]
    connected_at: float  # Unix 秒
    screenshot: bool = False


class ClaimStatus(Enum):
    PENDING = "pending"  # 等电脑上确认
    BAD_CODE = "bad_code"  # 不存在、过期、用过，不区分
    TOO_MANY = "too_many"  # 这个身份猜错太多次，码没有被查
    ALREADY_BOUND = "already_bound"
    DEVICE_LIMIT = "device_limit"
    BINDING_LIMIT = "binding_limit"
    SAME_NAME = "same_name"


@dataclass(frozen=True)
class ClaimResult:
    status: ClaimStatus
    device_name: str  # BAD_CODE 和 TOO_MANY 时为空


class BindOutcome(Enum):
    """一次待确认的结局；发起人自己取消的不通知。"""

    BOUND = "bound"
    DECLINED = "declined"
    EXPIRED = "expired"  # 超时，或因断线、重新取码等作废
    REFUSED = "refused"  # 确认时不满足条件或写库失败


class LinkEvents(Protocol):
    """连接服务向上层通知。回调在独立任务里执行，可以慢，关闭时会被取消。"""

    async def job_finished(self, job: store.Job) -> None:
        """任务刚进入终态（库里已是 ``notify_state=pending``），每个任务一次。"""
        ...

    async def bind_settled(
        self, ticket: PairTicket, device_name: str, outcome: BindOutcome
    ) -> None:
        """``claim`` 返回 ``PENDING`` 之后的结局，最多一次。"""
        ...

    async def approval_requested(
        self, pending: PendingApproval, still_open: Callable[[], bool]
    ) -> bool:
        """把询问发给任务所属的会话；False 表示没有问到。

        ``still_open`` 为假表示已被回答、作废或过期，不能再发。
        """
        ...


class _Attempt:
    """一个用掉了配对码、还没有结局的绑定请求。"""

    def __init__(self, ticket: PairTicket) -> None:
        self.ticket = ticket
        self.request_id = secrets.token_hex(_REQUEST_ID_BYTES)
        # 预检查通过、bind_pending 发给电脑之后才算；之前作废不通知任何人
        self.announced = False
        self.deadline = 0.0
        self.timer: asyncio.Task[None] | None = None
        # 电脑确认后、写库结束时给出是否绑上了
        self.written: asyncio.Future[bool] = asyncio.get_running_loop().create_future()


@dataclass(frozen=True)
class _RunWaiter:
    binding_id: int
    # None 表示不会再有回应
    future: asyncio.Future[RunResult | None]


class _Session:
    """一条已鉴权的连接。"""

    def __init__(
        self,
        ws: ServerConnection,
        device: store.Device,
        ip: str,
        limits: LinkLimits,
    ) -> None:
        self.ws = ws
        self.device = device
        self.device_id = device.id
        self.ip = ip
        self.connected_at = time.time()
        self.programs: tuple[ProgramInfo, ...] = ()
        self.synced = False
        self.screenshot = False
        self.bindings: dict[int, store.Binding] = {}
        self.shot: PendingShot | None = None
        self.shot_binding = 0
        self.waiters: dict[str, _RunWaiter] = {}
        # 配对状态：没有 / 有码（code_hash）/ 待确认（attempt）
        self.code_hash: str | None = None
        self.code_deadline = 0.0
        self.attempt: _Attempt | None = None
        self.pair_rate = RateLimit(limits.pair_requests, limits.pair_window)

    def release(self, binding_id: int | None = None) -> None:
        """放走等待者；给了 ``binding_id`` 就只放这个绑定的。可重复调用。"""
        for job_id, waiter in list(self.waiters.items()):
            if binding_id is None or waiter.binding_id == binding_id:
                if not waiter.future.done():
                    waiter.future.set_result(None)
                del self.waiters[job_id]
        if self.shot is not None and binding_id in (None, self.shot_binding):
            self.shot.finish(None)
            self.shot = None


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


def _source(identity: Identity) -> Source:
    return Source(kind=identity.kind, tail=identity.tail)


def _binding_info(binding: store.Binding) -> BindingInfo:
    return BindingInfo(
        binding_id=binding.id,
        kind=binding.identity.kind,
        tail=binding.identity.tail,
        group_tail=binding.identity.group_tail,
        bound_at=binding.bound_at.timestamp(),
    )


class PcLink:
    def __init__(  # noqa: PLR0913, PLR0917
        self,
        config: PcConfig,
        identity: ServerIdentity,
        pool: asyncpg.Pool,
        events: LinkEvents,
        limits: LinkLimits | None = None,
        guesses: GuessLimiter | None = None,
    ) -> None:
        self._config = config
        self._identity = identity
        self._pool = pool
        self._events = events
        self._limits = limits or LinkLimits()
        self._guesses = guesses or GuessLimiter()
        self._gate = Gate(self._limits.pending_total, self._limits.pending_per_ip)
        self._registrations = RegisterLimit(
            self._limits.register_per_ip, self._limits.register_total
        )
        self._server: Server | None = None
        self._current: dict[int, _Session] = {}
        self._codes: dict[str, _Session] = {}  # 配对码的哈希 → 发出它的会话
        self._locks: dict[int, asyncio.Lock] = {}
        # 正在写库的绑定请求 → 电脑名；会话这时可能已经断开
        self._writing: dict[_Attempt, str] = {}
        self._auth_rates: dict[int, RateLimit] = {}
        # 解除过的绑定号（不会复用）：挡住手里还拿着旧 Binding 的调用
        self._revoked: set[int] = set()
        self._approvals = ApprovalBook()
        self._tasks: set[asyncio.Task[None]] = set()

    # ── 生命周期 ──────────────────────────────────────────

    async def start(self) -> None:
        """开始监听。端口被占、证书读不了时抛异常，由调用方记日志。"""
        if self._server is not None:
            return
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(self._identity.cert_path, self._identity.key_path)
        try:
            await self._purge()
        except Exception as error:  # noqa: BLE001
            logger.warning("清理闲置设备失败: %s", type(error).__name__)
        self._server = await serve(
            self._handle,
            self._config.listen_host,
            self._config.listen_port,
            ssl=context,
            create_connection=gated_connection_class(self._gate),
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
        # 服务器串对所有人相同、不是秘密；只从日志里给出
        logger.info(
            "服务器串 %s",
            encode_server_string(
                self._config.public_address, self._identity.fingerprint
            ),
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
        for session in list(self._current.values()):
            self._retire(session)
            self._approvals.drop_device(session.device_id)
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

    async def claim(self, code: str, ticket: PairTicket) -> ClaimResult:
        """有人发来配对码。``PENDING`` 只表示在等电脑确认，不产生任何权限。"""
        identity = ticket.identity
        if not identity.is_complete or not ticket.origin_msg_id:
            return ClaimResult(ClaimStatus.BAD_CODE, "")
        if self._guesses.blocked(identity):
            return ClaimResult(ClaimStatus.TOO_MANY, "")
        session = self._take_code(hash_secret(normalize_pair_code(code)))
        if session is None:
            self._guesses.failed(identity)
            return ClaimResult(ClaimStatus.BAD_CODE, "")
        attempt = session.attempt = _Attempt(ticket)
        try:
            refusal = await asyncio.wait_for(
                store.check_binding(self._pool, session.device_id, identity),
                self._limits.handle_timeout,
            )
        except BaseException:
            if session.attempt is attempt:
                session.attempt = None
            raise
        if session.attempt is not attempt:
            # 查库期间断线、重新取码或被取消
            return ClaimResult(ClaimStatus.BAD_CODE, "")
        name = session.device.name
        if refusal is not None:
            session.attempt = None
            await self._refuse_claim(session, refusal)
            return ClaimResult(ClaimStatus[refusal.name], name)
        await self._announce(session, attempt)
        return ClaimResult(ClaimStatus.PENDING, name)

    async def _refuse_claim(
        self, session: _Session, refusal: store.BindRefusal
    ) -> None:
        """码已经消费掉了，电脑上要能看出为什么没有待确认。"""
        now = asyncio.get_running_loop().time()
        await self._send_quietly(
            session,
            PairRefused(
                message=f"配对码已用掉 {_REFUSAL_TEXT[refusal]}",
                retry_after=math.ceil(session.pair_rate.retry_after(now)),
            ),
        )

    async def cancel_pending(self, identity: Identity, device_name: str) -> bool:
        """发起人取消自己待确认的绑定；不再另发结果通知。

        返回 False 不代表没有绑定：确认可能正在写库（这里会等它写完，电脑
        这时断线了也一样）。调用方要再查一次 ``list_bindings``，查到就按正常
        解绑处理。
        """
        wanted = device_name.casefold()
        cancelled = False
        for session in list(self._current.values()):
            if session.device.name.casefold() != wanted:
                continue
            async with self._lock(session.device_id):
                attempt = session.attempt
                if attempt is None or attempt.ticket.identity != identity:
                    continue
                self._take_attempt(session)
                cancelled = True
                if attempt.announced:
                    await self._answer(session, attempt, _VOIDED_TEXT)
        writing = [
            attempt.written
            for attempt, name in self._writing.items()
            if name.casefold() == wanted and attempt.ticket.identity == identity
        ]
        if writing:
            # ``wait`` 在调用方被取消时不会连带取消这些 future
            await asyncio.wait(writing)
            if any(written.result() for written in writing):
                return False
        return cancelled

    async def unbind(self, binding: store.Binding) -> bool:
        """聊天里解绑。False 表示已经不在。

        数据库故障时抛异常；删除可能已经提交，随后在后台按库里的结果清理。
        """
        device_id = binding.device.id
        async with self._lock(device_id):
            try:
                deleted = await asyncio.wait_for(
                    store.delete_binding(self._pool, binding.id, binding.identity),
                    self._limits.handle_timeout,
                )
            except BaseException:
                self._spawn(self._reconcile(device_id, binding.id))
                raise
            # 没删到说明库里早就没有了，内存同样要清
            current = self._current.get(device_id)
            held = current is not None and binding.id in current.bindings
            session = self._revoke(device_id, binding.id)
            if session is not None and (deleted or held):
                await self._send_bindings(session)
        return deleted

    async def run(self, binding: store.Binding, message: Run) -> RunResult:
        """下发并等客户端应答。拒绝时任务已在库里标为 ``rejected``。"""
        session = self._reachable(binding)
        future: asyncio.Future[RunResult | None] = (
            asyncio.get_running_loop().create_future()
        )
        session.waiters[message.job_id] = _RunWaiter(binding.id, future)

        async def exchange() -> RunResult | None:
            # 与写帧之间不能有 await
            self._require(session, binding)
            await _send(session.ws, message)
            return await future

        try:
            result = await asyncio.wait_for(exchange(), self._limits.run_timeout)
        except (asyncio.TimeoutError, ConnectionClosed):
            result = None
        finally:
            session.waiters.pop(message.job_id, None)
        if result is None:
            if binding.id in self._revoked:
                raise BindingRevoked
            raise DeviceTimeout
        return result

    async def shot(self, binding: store.Binding, message: Shot) -> bytes:
        """要一张截图，返回 JPEG。图片只在内存里。"""
        session = self._reachable(binding)
        if session.shot is not None:
            raise ShotBusy
        pending = session.shot = PendingShot(message.request_id)
        session.shot_binding = binding.id

        async def exchange() -> bytes | ShotRefused | None:
            self._require(session, binding)
            await _send(session.ws, message)
            return await pending.waiter

        try:
            outcome = await asyncio.wait_for(exchange(), self._limits.shot_timeout)
        except (asyncio.TimeoutError, ConnectionClosed):
            outcome = None
        finally:
            # 超时和调用方被取消时也要释放缓冲
            pending.finish(None)
            if session.shot is pending:
                session.shot = None
        # 图收完到这里之间也可能解绑，返回前再核对一次
        if binding.id in self._revoked:
            raise BindingRevoked
        if outcome is None:
            raise DeviceTimeout
        if isinstance(outcome, ShotRefused):
            raise ShotFailed(outcome.message)
        return outcome

    async def stop(self, binding: store.Binding, job_id: str) -> None:
        """只停这个绑定发起的任务，否则抛 ``ForeignJob``，什么都不发。"""
        session = self._reachable(binding)

        async def send() -> None:
            job = await store.get_job(self._pool, job_id)
            # 与写帧之间不能有 await
            self._require(session, binding)
            if job is None or job.binding_id != binding.id:
                raise ForeignJob
            self._approvals.void_job(job_id)
            await _send(
                session.ws, Stop(job_id=job_id, source=_source(binding.identity))
            )

        try:
            await asyncio.wait_for(send(), self._limits.handle_timeout)
        except ConnectionClosed:
            raise DeviceOffline from None
        except asyncio.TimeoutError:
            raise DeviceTimeout from None

    async def answer(self, binding: store.Binding, result: ApprovalResult) -> None:
        """把用户的回答发给电脑；``result`` 要来自 ``take_approval``。"""
        session = self._reachable(binding)

        async def send() -> None:
            # 与写帧之间不能有 await
            self._require(session, binding)
            await _send(session.ws, result)

        try:
            await asyncio.wait_for(send(), self._limits.handle_timeout)
        except ConnectionClosed:
            raise DeviceOffline from None
        except asyncio.TimeoutError:
            raise DeviceTimeout from None

    def take_approval(self, identity: Identity, code: str) -> PendingApproval | None:
        """发起人回答时取走询问，用一次即失效。"""
        return self._approvals.take(identity, code)

    def pending_approval(self, binding_id: int) -> PendingApproval | None:
        return self._approvals.pending(binding_id)

    # ── 授权询问 ──────────────────────────────────────────

    async def _ask(self, session: _Session, request: ApprovalRequest) -> None:
        if not _storable(request.request_id):
            logger.info("设备 %d 的询问编号不合法，忽略", session.device_id)
            return
        job = None
        if _storable(request.job_id):
            job = await store.get_job(self._pool, request.job_id)
        # 到记下询问为止不能有 await
        if not self._is_current(session):
            return
        current = self._approvals.device_pending(session.device_id)
        if current is not None and current.request_id == request.request_id:
            return  # 同一询问重复到达
        binding = None
        if job is not None and job.device_id == session.device_id:
            binding = session.bindings.get(job.binding_id)
        pending = None
        if job is not None and binding is not None and not job.state.is_terminal:
            pending = self._approvals.open(job, binding, request)
        if pending is None:
            await self._undeliverable(
                session, request.request_id, request.job_id, binding
            )
            return
        # 发 QQ 消息可能很慢，不占连接的消息处理时限
        self._spawn(self._deliver_approval(session, pending))

    async def _deliver_approval(
        self, session: _Session, pending: PendingApproval
    ) -> None:
        def still_open() -> bool:
            return self._approvals.device_pending(pending.device_id) is pending

        delivered = False
        try:
            delivered = await self._events.approval_requested(pending, still_open)
        except Exception as error:  # noqa: BLE001
            logger.error("授权询问发送失败: %s", type(error).__name__)  # noqa: TRY400
        # 期间已被回答或作废的不用再管
        if not delivered and self._approvals.cancel(
            pending.device_id, pending.request_id
        ):
            await self._undeliverable(
                session, pending.request_id, pending.job_id, pending.binding
            )

    async def _undeliverable(
        self,
        session: _Session,
        request_id: str,
        job_id: str,
        binding: store.Binding | None,
    ) -> None:
        """``binding`` 为 None 时不带任何身份，别人的尾号不能发给这台电脑。"""
        source = (
            Source(kind=BindingKind.PRIVATE, tail="")
            if binding is None
            else _source(binding.identity)
        )
        await self._send_quietly(
            session,
            ApprovalResult(
                request_id=request_id,
                job_id=job_id,
                decision=ApprovalDecision.UNDELIVERABLE,
                source=source,
            ),
        )

    # ── 绑定与配对状态 ────────────────────────────────────

    def _lock(self, device_id: int) -> asyncio.Lock:
        return self._locks.setdefault(device_id, asyncio.Lock())

    def _require(self, session: _Session, binding: store.Binding) -> None:
        if binding.id in self._revoked or binding.id not in session.bindings:
            raise BindingRevoked

    def _reachable(self, binding: store.Binding) -> _Session:
        if binding.id in self._revoked:
            raise BindingRevoked
        session = self._online(binding.device.id)
        if session is None:
            raise DeviceOffline
        self._require(session, binding)
        return session

    def _revoke(self, device_id: int, binding_id: int) -> _Session | None:
        """库里删掉之后调用；返回需要下发新列表的会话。"""
        self._revoked.add(binding_id)
        self._approvals.drop_binding(binding_id)
        session = self._current.get(device_id)
        if session is not None:
            session.bindings.pop(binding_id, None)
            session.release(binding_id)
        return session

    async def _stored_bindings(self, device_id: int) -> list[store.Binding]:
        return await asyncio.wait_for(
            store.device_bindings(self._pool, device_id), self._limits.handle_timeout
        )

    async def _reconcile(self, device_id: int, binding_id: int) -> None:
        """删除结果不明时调用：内存里有、库里没有的绑定一律解除。"""
        async with self._lock(device_id):
            stored = {b.id for b in await self._stored_bindings(device_id)}
            session = self._current.get(device_id)
            held = set() if session is None else set(session.bindings)
            for gone in (held | {binding_id}) - stored:
                self._revoke(device_id, gone)
            if session is not None and held - stored:
                await self._send_bindings(session)

    async def _send_quietly(self, session: _Session, message: ServerMessage) -> None:
        """发给仍是当前的会话；发不出去只记日志。"""
        if not self._is_current(session):
            return
        try:
            await asyncio.wait_for(
                _send(session.ws, message), self._limits.close_timeout
            )
        except (asyncio.TimeoutError, ConnectionClosed):
            logger.info("设备 %d 没有收到 %s", session.device_id, message.type)

    async def _send_bindings(self, session: _Session) -> None:
        infos = [_binding_info(b) for b in session.bindings.values()]
        await self._send_quietly(session, Bindings(bindings=infos))

    def _take_code(self, code_hash: str) -> _Session | None:
        """消费配对码。"""
        session = self._codes.pop(code_hash, None)
        if session is None:
            return None
        session.code_hash = None
        if asyncio.get_running_loop().time() >= session.code_deadline:
            return None
        return session if self._online(session.device_id) is session else None

    def _take_attempt(self, session: _Session) -> _Attempt | None:
        attempt, session.attempt = session.attempt, None
        if attempt is not None and attempt.timer is not None:
            attempt.timer.cancel()
        return attempt

    def _void_pairing(self, session: _Session) -> _Attempt | None:
        """码和待确认一起作废；返回需要告诉电脑的那个请求。"""
        if session.code_hash is not None:
            self._codes.pop(session.code_hash, None)
            session.code_hash = None
        attempt = self._take_attempt(session)
        if attempt is None or not attempt.announced:
            return None
        self._settle(session, attempt, BindOutcome.EXPIRED)
        return attempt

    def _settle(
        self, session: _Session, attempt: _Attempt, outcome: BindOutcome
    ) -> None:
        self._spawn(
            self._events.bind_settled(attempt.ticket, session.device.name, outcome)
        )

    async def _answer(
        self, session: _Session, attempt: _Attempt, message: str, *, ok: bool = False
    ) -> None:
        await self._send_quietly(
            session, BindResult(request_id=attempt.request_id, ok=ok, message=message)
        )

    async def _announce(self, session: _Session, attempt: _Attempt) -> None:
        ttl = self._limits.confirm_ttl
        attempt.announced = True
        attempt.deadline = asyncio.get_running_loop().time() + ttl
        attempt.timer = self._spawn(self._expire(session, attempt))
        identity = attempt.ticket.identity
        await self._send_quietly(
            session,
            BindPending(
                request_id=attempt.request_id,
                kind=identity.kind,
                tail=identity.tail,
                group_tail=identity.group_tail,
                expires_at=time.time() + ttl,
            ),
        )

    async def _expire(self, session: _Session, attempt: _Attempt) -> None:
        await asyncio.sleep(self._limits.confirm_ttl)
        if session.attempt is not attempt:
            return
        attempt.timer = None  # 不能取消自己
        self._void_pairing(session)
        await self._answer(session, attempt, _EXPIRED_TEXT)

    async def _pair_request(self, session: _Session) -> None:
        now = asyncio.get_running_loop().time()
        if len(session.bindings) >= MAX_BINDINGS:
            await self._send_quietly(
                session,
                PairRefused(message="绑定已满 先移除几个", retry_after=0),
            )
            return
        if not session.pair_rate.allow(now):
            await self._send_quietly(
                session,
                PairRefused(
                    message="取码太频繁 稍后再试",
                    retry_after=math.ceil(session.pair_rate.retry_after(now)),
                ),
            )
            return
        voided = self._void_pairing(session)
        code = new_pair_code()
        session.code_hash = hash_secret(code)
        session.code_deadline = now + self._limits.pair_code_ttl
        self._codes[session.code_hash] = session
        if voided is not None:
            await self._answer(session, voided, _VOIDED_TEXT)
        expires_at = time.time() + self._limits.pair_code_ttl
        await self._send_quietly(session, PairCode(code=code, expires_at=expires_at))

    async def _confirm(self, session: _Session, message: BindConfirm) -> None:
        async with self._lock(session.device_id):
            attempt = session.attempt
            if (
                attempt is None
                or not attempt.announced
                or attempt.request_id != message.request_id
            ):
                logger.info("设备 %d 的确认对不上请求，忽略", session.device_id)
                return
            if asyncio.get_running_loop().time() >= attempt.deadline:
                self._void_pairing(session)
                await self._answer(session, attempt, _EXPIRED_TEXT)
                return
            self._take_attempt(session)
            if not message.accept:
                self._settle(session, attempt, BindOutcome.DECLINED)
                await self._answer(session, attempt, "已拒绝")
                return
            self._writing[attempt] = session.device.name
            await self._write_binding(session, attempt)

    async def _write_binding(self, session: _Session, attempt: _Attempt) -> None:
        """持有设备锁时调用。会话中途被替换也照写，由新会话加载。"""
        try:
            result = await store.add_binding(
                self._pool, session.device_id, attempt.ticket.identity
            )
        except store.DeviceGoneError:
            result = None
        except BaseException:
            # 超时、取消或断连时事务可能已经提交，查库后再下结论
            check = self._spawn(self._verify_binding(session, attempt))
            check.add_done_callback(lambda _: self._end_writing(attempt, bound=False))
            raise
        if not isinstance(result, store.Binding):
            self._end_writing(attempt, bound=False)
            self._settle(session, attempt, BindOutcome.REFUSED)
            text = "绑定没有成功" if result is None else _REFUSAL_TEXT[result]
            await self._answer(session, attempt, text)
            return
        session.bindings[result.id] = result
        self._end_writing(attempt, bound=True)
        logger.info("设备 %d 新增绑定", session.device_id)
        self._settle(session, attempt, BindOutcome.BOUND)
        await self._answer(session, attempt, "绑定好了", ok=True)
        await self._send_bindings(session)

    def _end_writing(self, attempt: _Attempt, *, bound: bool) -> None:
        """可重复调用，以第一次为准。"""
        self._writing.pop(attempt, None)
        if not attempt.written.done():
            attempt.written.set_result(bound)

    async def _verify_binding(self, session: _Session, attempt: _Attempt) -> None:
        """写库结果不明时调用；连库也查不到就按没绑上通知。"""
        async with self._lock(session.device_id):
            binding = None
            try:
                stored = await self._stored_bindings(session.device_id)
                identity = attempt.ticket.identity
                binding = next((b for b in stored if b.identity == identity), None)
            finally:
                outcome = BindOutcome.REFUSED if binding is None else BindOutcome.BOUND
                self._settle(session, attempt, outcome)
            if binding is None:
                await self._answer(session, attempt, "绑定没有成功")
                return
            current = self._current.get(session.device_id)
            if current is not None:
                current.bindings[binding.id] = binding
            self._end_writing(attempt, bound=True)
            await self._answer(session, attempt, "绑定好了", ok=True)
            if current is not None:
                await self._send_bindings(current)

    async def _unbind_from_device(self, session: _Session, binding_id: int) -> None:
        """电脑上的移除：条件带本连接的设备号。"""
        device_id = session.device_id
        async with self._lock(device_id):
            # 别的设备的编号不能进 _revoked，否则能让别人的绑定失效
            if binding_id in session.bindings:
                try:
                    await store.delete_device_binding(self._pool, binding_id, device_id)
                except BaseException:
                    self._spawn(self._reconcile(device_id, binding_id))
                    raise
                self._revoke(device_id, binding_id)
            # 等锁期间本连接可能已被替换
            await self._send_bindings(self._current.get(device_id, session))

    # ── 连接处理 ──────────────────────────────────────────

    def _online(self, device_id: int) -> _Session | None:
        session = self._current.get(device_id)
        if session is None or not session.synced or session.ws.state is not State.OPEN:
            return None
        return session

    def _is_current(self, session: _Session) -> bool:
        return self._current.get(session.device_id) is session

    def _retire(self, session: _Session) -> None:
        """不再是当前会话：放走等待者，配对状态作废。可重复调用。"""
        session.release()
        self._void_pairing(session)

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
        rate = RateLimit(self._limits.messages_per_minute, _MESSAGE_WINDOW)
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
        if isinstance(first, Register):
            await self._register(ws, first)
            return
        session = await self._authenticate(ws, first)
        if session is None:
            return
        try:
            await self._receive(session, rate)
        finally:
            await self._leave(session)

    async def _first_message(
        self, ws: ServerConnection, deadline: float, rate: RateLimit
    ) -> Auth | Register | None:
        """读到 ``auth`` 或 ``register`` 为止；返回 None 表示连接已按规则关闭。"""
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
            if isinstance(message, Auth | Register):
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

    async def _purge(self) -> None:
        removed = await asyncio.wait_for(
            store.purge_unbound(self._pool, UNBOUND_RETENTION, set(self._current)),
            self._limits.handle_timeout,
        )
        if removed:
            logger.info("清理了 %d 台闲置的未绑定设备", removed)

    async def _register(self, ws: ServerConnection, message: Register) -> None:
        """登记只换取令牌：回 ``registered`` 后关闭，客户端再用 ``auth`` 连接。"""
        device = None
        token = secrets.token_urlsafe(_TOKEN_BYTES)
        if self._registrations.allow(self._gate.ip(ws), ws.loop.time()):
            await self._purge()
            device = await asyncio.wait_for(
                store.register_device(self._pool, message.name, hash_secret(token)),
                self._limits.handle_timeout,
            )
        if device is None:
            await self._refuse(
                ws, CloseCode.TOO_MANY, REGISTER_LIMITED, "登记太多了 稍后再试"
            )
            return
        await asyncio.wait_for(
            _send(ws, Registered(device_id=device.id, token=token, name=device.name)),
            self._limits.handle_timeout,
        )
        logger.info("设备 %d 登记成功", device.id)
        self._gate.leave(ws)
        await ws.close()

    async def _authenticate(
        self, ws: ServerConnection, message: Auth
    ) -> _Session | None:
        device = await asyncio.wait_for(
            store.authenticate(
                self._pool, message.device_id, hash_secret(message.token)
            ),
            self._limits.handle_timeout,
        )
        if device is None:
            await self._refuse(
                ws, CloseCode.UNAUTHORIZED, "unauthorized", "令牌无效 请重新登记"
            )
            return None
        # 同一设备反复重连会不停顶掉旧连接，而旧连接不占任何上限
        rate = self._auth_rates.setdefault(
            device.id, RateLimit(self._limits.auth_per_device, _AUTH_WINDOW)
        )
        if not rate.allow(ws.loop.time()):
            await ws.close(CloseCode.TOO_MANY)
            return None
        # 首次加载也在锁里：加载途中的移除不能被旧结果覆盖
        async with self._lock(device.id):
            return await self._admit(ws, device)

    def _has_room(self, device_id: int, ip: str, *, bound: bool) -> bool:
        """同一设备的旧会话不占名额。"""
        others = [
            s
            for s in self._current.values()
            if s.device_id != device_id and bool(s.bindings) is bound
        ]
        if bound:
            return len(others) < self._limits.sessions
        return (
            len(others) < self._limits.unbound_sessions
            and sum(s.ip == ip for s in others) < self._limits.unbound_per_ip
        )

    async def _admit(
        self, ws: ServerConnection, device: store.Device
    ) -> _Session | None:
        bindings = await self._stored_bindings(device.id)
        # 从这里到写入 _current 不能有 await
        # 查库期间就断了的连接，不能把还活着的旧会话顶掉
        if ws.state is not State.OPEN:
            return None
        ip = self._gate.ip(ws)
        if not self._has_room(device.id, ip, bound=bool(bindings)):
            await ws.close(CloseCode.TOO_MANY)
            return None
        session = _Session(ws, device, ip, self._limits)
        session.bindings = {b.id: b for b in bindings}
        previous = self._current.get(device.id)
        self._current[device.id] = session
        self._gate.leave(ws)
        if previous is not None:
            self._approvals.drop_device(device.id)
            self._retire(previous)
            self._spawn(previous.ws.close(CloseCode.REPLACED))
        try:
            await asyncio.wait_for(
                _send(ws, Ready(server_time=time.time(), name=device.name)),
                self._limits.handle_timeout,
            )
            await self._send_bindings(session)
        except BaseException:
            await self._leave(session)
            raise
        logger.info("设备 %d 已连接", device.id)
        return session

    async def _leave(self, session: _Session) -> None:
        """连接结束。已被替换的旧会话不动当前状态。"""
        self._retire(session)
        if not self._is_current(session):
            return
        del self._current[session.device_id]
        # 只在仍是当前会话时作废：被顶掉的旧连接收尾不能带走新连接的询问
        self._approvals.drop_device(session.device_id)
        logger.info("设备 %d 已断开", session.device_id)
        try:
            await asyncio.wait_for(
                store.touch_device(self._pool, session.device_id),
                self._limits.handle_timeout,
            )
        except Exception as error:  # noqa: BLE001
            logger.warning("记录最后在线时间失败: %s", type(error).__name__)

    async def _receive(self, session: _Session, rate: RateLimit) -> None:
        while True:
            raw = await session.ws.recv()
            if not self._is_current(session):
                # 现在返回会以 1000 关闭，可能抢在替换方给的关闭码之前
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
            self._shot_error(session, message)
        elif isinstance(message, ApprovalRequest | ApprovalCancel):
            await self._approval(session, message)
        elif isinstance(message, PairRequest | BindConfirm | Unbind):
            await self._pairing(session, message)
        elif isinstance(message, Event):
            logger.info("设备 %d 发来事件，当前版本丢弃", session.device_id)
        elif isinstance(message, Auth | Register):
            msg = f"鉴权后收到 {message.type}"
            raise ProtocolError(msg)

    def _shot_error(self, session: _Session, message: ShotError) -> None:
        pending = session.shot
        if pending is not None and pending.request_id == message.request_id:
            pending.finish(ShotRefused(message.message))

    async def _approval(
        self, session: _Session, message: ApprovalRequest | ApprovalCancel
    ) -> None:
        if isinstance(message, ApprovalRequest):
            await self._ask(session, message)
        else:
            self._approvals.cancel(session.device_id, message.request_id)

    async def _pairing(
        self, session: _Session, message: PairRequest | BindConfirm | Unbind
    ) -> None:
        if not session.synced:
            logger.info("设备 %d 在 sync 之前发来配对消息，忽略", session.device_id)
        elif isinstance(message, PairRequest):
            await self._pair_request(session)
        elif isinstance(message, BindConfirm):
            await self._confirm(session, message)
        else:
            await self._unbind_from_device(session, message.binding_id)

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
            self._finished(job)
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
            self._finished(job)

    async def _report(self, session: _Session, report: JobReport) -> None:
        if report.attachments:
            logger.info("设备 %d 上报了附件，当前版本忽略", session.device_id)
        job = None
        if _storable(report.job_id):
            job = await store.apply_report(self._pool, session.device_id, report)
        # 先安排回报：之后发确认失败时，这个任务不会再从 apply_report 返回
        if job is not None and job.state.is_terminal:
            self._finished(job)
        # 终态一律确认（旧序号、别人的任务号也一样），回应里不含任何库内信息
        if report.state.is_terminal:
            await _send(session.ws, JobAck(job_id=report.job_id, seq=report.seq))

    def _finished(self, job: store.Job) -> None:
        """任务刚进入终态。"""
        self._approvals.drop_job(job.id)
        self._spawn(self._events.job_finished(job))

    async def _run_result(self, session: _Session, result: RunResult) -> None:
        # 超时之后才到的拒绝也要落库；reject_job 只改本设备的 pending 任务
        if not result.accepted and _storable(result.job_id):
            message = _BUSY_TEXT if result.code == BUSY_CODE else result.message
            await store.reject_job(
                self._pool, session.device_id, result.job_id, message
            )
        waiter = session.waiters.get(result.job_id)
        if waiter is not None and not waiter.future.done():
            waiter.future.set_result(result)

    # ── 后台任务 ──────────────────────────────────────────

    def _spawn(self, work: Coroutine[None, None, None]) -> asyncio.Task[None]:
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
        return task

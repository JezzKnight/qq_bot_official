"""结果投递与补报。

55 分钟内被动回复原消息，之后发主动消息；都不成功记为 ``failed``，由
``/pc`` 指令带出。同一个任务按任务号互斥：连接服务的回调和启动后的补投
可能同时处理它。
"""

from __future__ import annotations

import asyncio
import logging
import weakref
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import TYPE_CHECKING, Protocol

from nonebot.adapters.qq import MessageSegment
from nonebot.adapters.qq.exception import (
    ActionFailed,
    AuditException,
    NetworkError,
    RateLimitException,
)

from qq_bot.pc import store
from qq_bot.pc.protocol import JobState
from qq_bot.platform.qqbot.reply import normalize_typing

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import asyncpg

    from qq_bot.pc.binding import BindTicket, Owner

logger = logging.getLogger(__name__)

PASSIVE_WINDOW = timedelta(minutes=55)
STALE_AFTER = timedelta(hours=24)
RETRY_DELAYS = (5.0, 30.0, 120.0)
SEND_TIMEOUT = 25.0
# 固定序号：重试同一条被动回复时平台会去重。指令回复从 1 起编号，避开它
RESULT_MSG_SEQ = 100
BOUND_MSG_SEQ = 101

_DUPLICATE = frozenset({40054005})
_AUDITING = frozenset({304023, 304024})
_ACCEPTED_STATUS = frozenset({201, 202})
# 被动回复超时超次、消息过期、msg_id 无效：改走主动消息
_PASSIVE_UNUSABLE = frozenset({40034128, 40034005, 304103, 40034024})
_RETRYABLE = frozenset({40034100, 50055002})

_HEADLINES = {
    JobState.SUCCEEDED: "跑完了",
    JobState.FAILED: "没跑完",
    JobState.TIMED_OUT: "超时了",
    JobState.STOPPED: "已停止",
    JobState.INTERRUPTED: "中途断了",
    JobState.REJECTED: "没有接受",
    JobState.LOST: "没有记录 说不准跑没跑",
}
# 只有这几种结局的用时有意义
TIMED_STATES = frozenset({JobState.SUCCEEDED, JobState.TIMED_OUT, JobState.STOPPED})


class SendBot(Protocol):
    """``nonebot.adapters.qq.Bot`` 中用到的部分。"""

    async def send_to_c2c(
        self,
        openid: str,
        message: MessageSegment,
        msg_id: str | None = None,
        msg_seq: int | None = None,
    ) -> object: ...


class _Outcome(Enum):
    SENT = "sent"
    FAILED = "failed"
    PENDING = "pending"  # 机器人没连接，等它连上
    USE_ACTIVE = "use_active"
    RETRY = "retry"


_FINAL = {
    _Outcome.SENT: store.NotifyState.SENT,
    _Outcome.FAILED: store.NotifyState.FAILED,
    _Outcome.PENDING: store.NotifyState.PENDING,
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_duration(delta: timedelta) -> str:
    hours, minutes = divmod(max(int(delta.total_seconds()), 0) // 60, 60)
    if hours and minutes:
        return f"{hours} 小时 {minutes} 分"
    if hours:
        return f"{hours} 小时"
    return f"{minutes} 分" if minutes else "不到 1 分钟"


def result_text(job: store.Job) -> str:
    text = f"{job.device_name} {job.title} {_HEADLINES.get(job.state, job.state.value)}"
    if job.state in TIMED_STATES and job.finished_at is not None:
        text += f" 用时 {format_duration(job.finished_at - job.created_at)}"
    return f"{text}\n{job.summary}" if job.summary else text


def _classify(error: ActionFailed, *, passive: bool) -> _Outcome:
    body = error.body or {}
    codes = {body.get("code"), body.get("err_code")}
    logger.warning(
        "电脑结果发送被拒 status=%s code=%s passive=%s",
        error.status_code,
        body.get("code"),
        passive,
    )
    if codes & (_DUPLICATE | _AUDITING) or error.status_code in _ACCEPTED_STATUS:
        return _Outcome.SENT
    if passive and codes & _PASSIVE_UNUSABLE:
        return _Outcome.USE_ACTIVE
    if codes & _RETRYABLE or isinstance(error, RateLimitException):
        return _Outcome.RETRY
    # 包括用户拒收 40054013、无权限 40034105
    return _Outcome.FAILED


class Notifier:
    def __init__(
        self,
        pool: asyncpg.Pool,
        bots: Callable[[str], SendBot | None],
        *,
        clock: Callable[[], datetime] = utc_now,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._pool = pool
        self._bots = bots
        self._clock = clock
        self._sleep = sleep
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = (
            weakref.WeakValueDictionary()
        )

    async def deliver(self, job: store.Job) -> store.NotifyState:
        """投递一个任务的结果并落库；不在待投递状态的什么都不做。"""
        lock = self._locks.get(job.id)
        if lock is None:
            lock = self._locks[job.id] = asyncio.Lock()
        async with lock:
            # 以库里的最新记录为准：可能刚被另一路投递过，或设备已解绑
            current = await store.get_job(self._pool, job.id)
            if current is None:
                return store.NotifyState.NONE
            if current.notify_state is not store.NotifyState.PENDING:
                return current.notify_state
            finished = current.finished_at or current.updated_at
            if self._clock() - finished > STALE_AFTER:
                state = store.NotifyState.FAILED
            else:
                state = await self._send(
                    current.owner,
                    result_text(current),
                    origin_msg_id=current.origin_msg_id,
                    msg_seq=RESULT_MSG_SEQ,
                    passive_until=current.created_at + PASSIVE_WINDOW,
                )
            if state is not store.NotifyState.PENDING:
                await store.set_notify_state(self._pool, current.id, state)
            return state

    async def flush(self, bot_id: str) -> None:
        """启动或机器人重连后补投。"""
        for job in await store.undelivered(self._pool, bot_id):
            await self._deliver_safely(job)

    async def _deliver_safely(self, job: store.Job) -> None:
        try:
            await self.deliver(job)
        except Exception as error:  # noqa: BLE001 —— 一条失败不影响其余
            logger.error("补投任务结果失败: %s", type(error).__name__)  # noqa: TRY400

    async def device_bound(self, device: store.Device, ticket: BindTicket) -> None:
        """主动告知绑定成功。只发这一次，发不出去只记日志。"""
        text = (
            f"{device.name} 绑定好了 标识 {device.owner.user_openid[-6:]} "
            "发 /pc 看看能用什么"
        )
        state = await self._send(
            device.owner,
            text,
            origin_msg_id=ticket.origin_msg_id,
            msg_seq=BOUND_MSG_SEQ,
            passive_until=self._clock() + PASSIVE_WINDOW,
        )
        if state is not store.NotifyState.SENT:
            logger.warning("设备 %d 的绑定成功提示没有发出", device.id)

    async def _send(
        self,
        owner: Owner,
        text: str,
        *,
        origin_msg_id: str,
        msg_seq: int,
        passive_until: datetime,
    ) -> store.NotifyState:
        message = MessageSegment.text(normalize_typing(text))
        if self._clock() < passive_until:
            outcome = await self._attempt(owner, message, origin_msg_id, msg_seq)
            if outcome is not _Outcome.USE_ACTIVE:
                return _FINAL[outcome]
        return _FINAL[await self._attempt(owner, message, None, None)]

    async def _attempt(
        self,
        owner: Owner,
        message: MessageSegment,
        msg_id: str | None,
        msg_seq: int | None,
    ) -> _Outcome:
        """按一种方式发送（``msg_id`` 为 None 即主动消息），含重试。"""
        passive = msg_id is not None
        for delay in (0.0, *RETRY_DELAYS):
            if delay:
                await self._sleep(delay)
            bot = self._bots(owner.bot_id)
            if bot is None:
                return _Outcome.PENDING
            outcome = await self._once(bot, owner, message, msg_id, msg_seq, passive)
            if outcome is not _Outcome.RETRY:
                return outcome
        return _Outcome.FAILED

    async def _once(  # noqa: PLR0913, PLR0917
        self,
        bot: SendBot,
        owner: Owner,
        message: MessageSegment,
        msg_id: str | None,
        msg_seq: int | None,
        passive: bool,  # noqa: FBT001
    ) -> _Outcome:
        try:
            await asyncio.wait_for(
                bot.send_to_c2c(
                    openid=owner.user_openid,
                    message=message,
                    msg_id=msg_id,
                    msg_seq=msg_seq,
                ),
                SEND_TIMEOUT,
            )
        except AuditException:
            return _Outcome.SENT
        except ActionFailed as error:
            return _classify(error, passive=passive)
        except (NetworkError, asyncio.TimeoutError):
            logger.warning("电脑结果发送网络错误 passive=%s", passive)
            # 主动消息没有去重依据，适配器又不区分超时与其他网络错误，一律不重发
            return _Outcome.RETRY if passive else _Outcome.FAILED
        except Exception as error:  # noqa: BLE001
            logger.error("电脑结果发送失败: %s", type(error).__name__)  # noqa: TRY400
            return _Outcome.FAILED
        return _Outcome.SENT

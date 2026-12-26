"""结果投递与补报。

发起任务的是哪个身份就发回哪个会话（群或私聊）。55 分钟内被动回复原消息，
之后发主动消息；都不成功记为 ``failed``，由同一身份的 ``/pc`` 指令带出。
``/pc ai`` 的结论分段发送，第一段决定投递状态；授权询问也从这里发。
发起人回答过询问的任务，被动回复改用他回答的那条消息。

同一个任务按任务号互斥：连接服务的回调和启动后的补投可能同时处理它。
每次发送前重新确认绑定还在（解绑会级联删掉任务记录）。

主动投递的结果优先发 Markdown，接口明确拒绝时同一方式改发纯文本。
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
import weakref
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from http import HTTPStatus
from typing import TYPE_CHECKING, Protocol

from nonebot.adapters.qq import MessageSegment
from nonebot.adapters.qq.exception import (
    ActionFailed,
    AuditException,
    NetworkError,
    RateLimitException,
)

from qq_bot.pc import store
from qq_bot.pc.link import BindOutcome
from qq_bot.pc.protocol import BindingKind, JobState
from qq_bot.platform.qqbot.reply import normalize_typing
from qq_bot.platform.qqbot.sampling import skip_sampling

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import asyncpg

    from qq_bot.pc.approval import PendingApproval
    from qq_bot.pc.binding import Identity, PairTicket

logger = logging.getLogger(__name__)

PASSIVE_WINDOW = timedelta(minutes=55)
STALE_AFTER = timedelta(hours=24)
RETRY_DELAYS = (5.0, 30.0, 120.0)
SEND_TIMEOUT = 25.0
# 固定序号：重试同一条被动回复时平台会去重。指令回复从 1 起编号，避开它
RESULT_MSG_SEQ = 100
BOUND_MSG_SEQ = 101
# 询问从 110 起，同一任务每问一次加一。结论分段用 100 到 102
APPROVAL_MSG_SEQ = 110
APPROVAL_RETRY_DELAYS = (5.0,)
SEGMENT_LIMIT = 1000
MAX_SEGMENTS = 3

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
# 程序自称完成但没人核实过：任何一处都不能说成成功
UNVERIFIED = "已结束 结果未核实"
# 只有这几种结局的用时有意义
TIMED_STATES = frozenset({JobState.SUCCEEDED, JobState.TIMED_OUT, JobState.STOPPED})

_DECLINED = "电脑上没有同意 这次绑定作废"
_EXPIRED = "没等到确认 这次绑定作废"
_REFUSED = "这次绑定没有成功 在电脑上重新取一个配对码再试"


# 客户端传来的文字不能被当成 Markdown、链接或提及。平台没有说明反斜杠转义
# 是否有效，这里直接换成全角字符（与半角的码位差固定）
_TO_FULLWIDTH = 0xFEE0
_INERT = {ord(mark): ord(mark) + _TO_FULLWIDTH for mark in "\\`*_~[]<>#|@&"}
# 行首才有语法含义的标记
_LEADING_MARK = {ord(mark): ord(mark) + _TO_FULLWIDTH for mark in "-+="}
_ORDERED_MARK = re.compile(r"^(\d+)[.)](?=\s|$)")
# 群里的纯文本不转义，尖括号会被平台当成提及等标签解析
_NO_TAGS = str.maketrans("<>", "\uff1c\uff1e")


def plain_text(text: str) -> str:
    """纯文本消息发出前统一过这里，让 ``<...>`` 只按字面显示。"""
    return text.translate(_NO_TAGS)


class SendBot(Protocol):
    """``nonebot.adapters.qq.Bot`` 中用到的部分。"""

    async def send_to_c2c(
        self,
        openid: str,
        message: MessageSegment,
        msg_id: str | None = None,
        msg_seq: int | None = None,
    ) -> object: ...

    async def send_to_group(
        self,
        group_openid: str,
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
    REFUSED = "refused"  # 接口明确拒绝，消息确定没发出
    REVOKED = "revoked"  # 绑定已经解除，不再发送


_FINAL = {
    _Outcome.SENT: store.NotifyState.SENT,
    _Outcome.FAILED: store.NotifyState.FAILED,
    _Outcome.PENDING: store.NotifyState.PENDING,
    _Outcome.REFUSED: store.NotifyState.FAILED,
    _Outcome.REVOKED: store.NotifyState.NONE,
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


def _headline(job: store.Job, device_name: str, title: str) -> str:
    word = _HEADLINES.get(job.state, job.state.value)
    if job.unverified and job.state is JobState.SUCCEEDED:
        word = UNVERIFIED
    text = f"{device_name} {title} {word}"
    if job.state in TIMED_STATES and job.finished_at is not None:
        text += f" 用时 {format_duration(job.finished_at - job.created_at)}"
    return text


def result_text(job: store.Job) -> str:
    text = _headline(job, job.device_name, job.title)
    return f"{text}\n{job.summary}" if job.summary else text


def _inert(line: str) -> str:
    """让一行外来文字在 Markdown 里只按字面显示。"""
    # 合并空白：行首缩进会变成代码块，标题里的换行会截断加粗
    line = " ".join(line.split()).translate(_INERT).replace("://", "\uff1a//")
    if line.startswith(("-", "+", "=")):
        line = line[0].translate(_LEADING_MARK) + line[1:]
    return _ORDERED_MARK.sub("\\1\uff0e", line)


def _markdown(title: str, body: str) -> str:
    """``title`` 要已经处理过语法；正文每行一个列表项。"""
    items = [
        f"- {line}" for line in map(_inert, normalize_typing(body).splitlines()) if line
    ]
    head = f"**{title}**"
    return "\n".join([head, "", *items]) if items else head


def result_markdown(job: store.Job, prefix: str = "") -> str:
    """加粗的标题行，摘要每行一个列表项（单个换行会被 Markdown 合并）。"""
    title = _headline(job, _inert(job.device_name), _inert(job.title))
    return _markdown(f"{prefix}{title}", job.summary)


def split_result(text: str) -> list[str]:
    """按段落切成每段 ≤1000 字、最多 3 段。

    结论限长 3000 字（超长的标注由客户端写进正文），所以按段落装不下时改按
    字数切，不丢字。
    """
    text = text.strip()
    parts: list[str] = []
    current = ""
    for line in text.splitlines():
        joined = f"{current}\n{line}" if current else line
        if len(joined) <= SEGMENT_LIMIT:
            current = joined
            continue
        if current:
            parts.append(current)
        rest = line
        while len(rest) > SEGMENT_LIMIT:
            parts.append(rest[:SEGMENT_LIMIT])
            rest = rest[SEGMENT_LIMIT:]
        current = rest
    if current:
        parts.append(current)
    if len(parts) > MAX_SEGMENTS:
        starts = range(0, len(text), SEGMENT_LIMIT)
        parts = [text[i : i + SEGMENT_LIMIT] for i in starts][:MAX_SEGMENTS]
    return parts


@dataclass(frozen=True)
class _Segment:
    """结果的一段。``title`` 和 ``markdown_title`` 是同一行标题。"""

    title: str
    markdown_title: str
    body: str


def _segments(job: store.Job) -> list[_Segment]:
    """没有完整结论的任务就是一段摘要。"""
    bodies = split_result(job.result) or [job.summary]
    total = len(bodies)
    names = (job.device_name, job.title)
    inert = (_inert(job.device_name), _inert(job.title))
    segments = []
    for number, body in enumerate(bodies, start=1):
        label = f" {number}/{total}" if total > 1 else ""
        if number == 1:
            title, marked = _headline(job, *names), _headline(job, *inert)
        else:
            title, marked = " ".join(names), " ".join(inert)
        segments.append(_Segment(title + label, marked + label, body))
    return segments


def _time_left(seconds: float) -> str:
    minutes, rest = divmod(max(math.ceil(seconds), 0), 60)
    if not rest:
        return f"{minutes} 分钟"
    return f"{minutes} 分 {rest} 秒" if minutes else f"{rest} 秒"


def _reply_to(job: store.Job) -> tuple[str, datetime]:
    """被动回复用哪条消息，以及它的时间。"""
    if job.reply_msg_id and job.reply_at is not None:
        return job.reply_msg_id, job.reply_at
    return job.origin_msg_id, job.created_at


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
    # 包括用户拒收 40054013、无权限 40034105。5xx 说不准有没有发出
    if HTTPStatus.BAD_REQUEST <= error.status_code < HTTPStatus.INTERNAL_SERVER_ERROR:
        return _Outcome.REFUSED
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
            # 以库里的最新记录为准：可能刚被另一路投递过，或已经解绑
            current = await store.get_job(self._pool, job.id)
            if current is None:
                return store.NotifyState.NONE
            if current.notify_state is not store.NotifyState.PENDING:
                return current.notify_state
            finished = current.finished_at or current.updated_at
            if self._clock() - finished > STALE_AFTER:
                state = store.NotifyState.FAILED
            else:
                state = await self._send_segment(current, 0)
            if state not in (store.NotifyState.PENDING, store.NotifyState.NONE):
                await store.set_notify_state(self._pool, current.id, state)
            if state is store.NotifyState.SENT:
                await self._send_rest(current)
            return state

    async def _send_rest(self, job: store.Job) -> None:
        """后续各段：只在第一段发出后依次发，失败只记日志，不重发整条。"""
        for index in range(1, len(_segments(job))):
            state = await self._send_segment(job, index)
            if state is store.NotifyState.NONE:  # 已经解绑
                return
            if state is not store.NotifyState.SENT:
                logger.warning("电脑结果第 %d 段没有发出: %s", index + 1, state.value)

    async def ask_approval(
        self, pending: PendingApproval, still_open: Callable[[], bool]
    ) -> bool:
        """把授权询问发到任务所属的会话；False 表示没问到。

        先被动回复，发不出去改主动消息。重复送达无害：码只能用一次。
        """

        async def alive() -> bool:
            job = await store.get_job(self._pool, pending.job_id)
            # ``still_open`` 放在查库之后：它和发送之间不能有等待
            return job is not None and not job.state.is_terminal and still_open()

        job = await store.get_job(self._pool, pending.job_id)
        if job is None:
            return False
        identity = job.identity
        # 名称来自客户端：压成一行，免得伪造出别的指令行
        subject = " ".join(pending.subject.split())
        text = (
            f"{job.device_name} 的 AI 想使用「{subject}」\n"
            f"允许本次 /pc allow {pending.code}\n"
            f"拒绝 /pc deny {pending.code}\n"
            f"{_time_left(pending.expires_at - self._clock().timestamp())}内有效 "
            "不回答就停止任务"
        )
        named = text
        if identity.kind is BindingKind.GROUP:
            named = f"标识 {identity.tail} {text}"
        msg_id, since = _reply_to(job)
        if self._clock() < since + PASSIVE_WINDOW:
            outcome = await self._attempt(
                identity,
                MessageSegment.text(plain_text(normalize_typing(text))),
                msg_id,
                APPROVAL_MSG_SEQ + pending.sequence,
                alive,
                APPROVAL_RETRY_DELAYS,
            )
            if outcome in (_Outcome.SENT, _Outcome.REVOKED):
                return outcome is _Outcome.SENT
        outcome = await self._attempt(
            identity,
            MessageSegment.text(plain_text(normalize_typing(named))),
            None,
            None,
            alive,
            (),
        )
        return outcome is _Outcome.SENT

    async def flush(self, bot_id: str) -> None:
        """启动或机器人重连后补投。"""
        for job in await store.undelivered(self._pool, bot_id):
            await self._deliver_safely(job)

    async def _deliver_safely(self, job: store.Job) -> None:
        try:
            await self.deliver(job)
        except Exception as error:  # noqa: BLE001 —— 一条失败不影响其余
            logger.error("补投任务结果失败: %s", type(error).__name__)  # noqa: TRY400

    async def bind_settled(
        self, ticket: PairTicket, device_name: str, outcome: BindOutcome
    ) -> None:
        """告知绑定结局：只回复原消息，发不出去只记日志。"""
        identity = ticket.identity
        text = {
            BindOutcome.BOUND: (
                f"{device_name} 绑定好了 标识 {identity.tail} 发 /pc 看看能用什么"
            ),
            BindOutcome.DECLINED: _DECLINED,
            BindOutcome.EXPIRED: _EXPIRED,
            BindOutcome.REFUSED: _REFUSED,
        }[outcome]
        message = MessageSegment.text(plain_text(normalize_typing(text)))
        result = await self._attempt(
            identity, message, ticket.origin_msg_id, BOUND_MSG_SEQ
        )
        if result is not _Outcome.SENT:
            logger.warning("绑定结果提示没有发出: %s", result.value)

    async def _send_segment(self, job: store.Job, index: int) -> store.NotifyState:
        async def alive() -> bool:
            return await store.get_job(self._pool, job.id) is not None

        identity = job.identity
        segment = _segments(job)[index]
        msg_seq = RESULT_MSG_SEQ + index

        def forms_for(prefix: str) -> tuple[MessageSegment, MessageSegment]:
            text = f"{prefix}{segment.title}"
            if segment.body:
                text += f"\n{segment.body}"
            marked = f"{_inert(prefix)} " if prefix else ""
            return (
                MessageSegment.markdown(
                    _markdown(marked + segment.markdown_title, segment.body)
                ),
                MessageSegment.text(plain_text(normalize_typing(text))),
            )

        passive = forms_for("")
        active = passive
        if identity.kind is BindingKind.GROUP:
            # 群主动消息看不出在回复谁，标题行前加发起人的尾号
            active = forms_for(f"标识 {identity.tail} ")
        # 按优先级排列；被拒绝的格式从列表里去掉，改走主动时不再尝试
        forms = list(zip(passive, active, strict=True))
        msg_id, since = _reply_to(job)
        if self._clock() < since + PASSIVE_WINDOW:
            outcome = await self._attempt_forms(identity, forms, msg_id, msg_seq, alive)
            if outcome is not _Outcome.USE_ACTIVE:
                return _FINAL[outcome]
        return _FINAL[await self._attempt_forms(identity, forms, None, None, alive)]

    async def _attempt_forms(
        self,
        identity: Identity,
        forms: list[tuple[MessageSegment, MessageSegment]],
        msg_id: str | None,
        msg_seq: int | None,
        alive: Callable[[], Awaitable[bool]],
    ) -> _Outcome:
        """``forms`` 每项是同一格式的（被动版，主动版）。"""
        side = 1 if msg_id is None else 0
        outcome = await self._attempt(identity, forms[0][side], msg_id, msg_seq, alive)
        if outcome is _Outcome.REFUSED and len(forms) > 1:
            logger.warning("电脑结果的 Markdown 被拒 改发纯文本")
            del forms[0]
            outcome = await self._attempt(
                identity, forms[0][side], msg_id, msg_seq, alive
            )
        return outcome

    async def _attempt(  # noqa: PLR0913, PLR0917
        self,
        identity: Identity,
        message: MessageSegment,
        msg_id: str | None,
        msg_seq: int | None,
        alive: Callable[[], Awaitable[bool]] | None = None,
        retries: tuple[float, ...] = RETRY_DELAYS,
    ) -> _Outcome:
        """按一种方式发送（``msg_id`` 为 None 即主动消息），含重试。"""
        passive = msg_id is not None
        for delay in (0.0, *retries):
            if delay:
                await self._sleep(delay)
            # 与发送之间不能再有别的等待：重试间隔里可能已经解绑
            if alive is not None and not await alive():
                return _Outcome.REVOKED
            bot = self._bots(identity.bot_id)
            if bot is None:
                return _Outcome.PENDING
            outcome = await self._once(bot, identity, message, msg_id, msg_seq, passive)
            if outcome is not _Outcome.RETRY:
                return outcome
        return _Outcome.FAILED

    async def _once(  # noqa: PLR0913, PLR0917
        self,
        bot: SendBot,
        identity: Identity,
        message: MessageSegment,
        msg_id: str | None,
        msg_seq: int | None,
        passive: bool,  # noqa: FBT001
    ) -> _Outcome:
        if identity.kind is BindingKind.GROUP:
            send = bot.send_to_group(
                group_openid=identity.group_openid,
                message=message,
                msg_id=msg_id,
                msg_seq=msg_seq,
            )
        else:
            send = bot.send_to_c2c(
                openid=identity.openid,
                message=message,
                msg_id=msg_id,
                msg_seq=msg_seq,
            )
        try:
            with skip_sampling():
                await asyncio.wait_for(send, SEND_TIMEOUT)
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

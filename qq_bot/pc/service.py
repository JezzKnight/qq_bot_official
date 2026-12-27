"""``/pc`` 指令与回复文案。

查电脑和任务一律带完整的 ``Identity``：别人的电脑和不存在的电脑在这里
没有区别。群里的回复全群可见，只能出现发起人自己的电脑名、程序标题、
进度、结果和尾号。
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from collections import deque
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Protocol
from zoneinfo import ZoneInfo

import asyncpg

from qq_bot.pc import store
from qq_bot.pc.actions import (
    ActionError,
    ResolvedAction,
    find_program,
    needs_update,
    resolve,
    value_hint,
)
from qq_bot.pc.binding import CONFIRM_TTL, PairTicket
from qq_bot.pc.link import (
    SHOT_TIMEOUT_SECONDS,
    BindingRevoked,
    ClaimStatus,
    DeviceOffline,
    DeviceTimeout,
    ShotBusy,
    ShotFailed,
)
from qq_bot.pc.notify import (
    TIMED_STATES,
    UNVERIFIED,
    display_title,
    format_duration,
    plain_text,
    result_text,
    state_word,
    terminal_stats,
    utc_now,
)
from qq_bot.pc.protocol import (
    BUSY_CODE,
    CLOSE_ACTION,
    PROMPT_LIMIT,
    ApprovalDecision,
    ApprovalResult,
    BindingKind,
    JobState,
    Run,
    Shot,
    Source,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from qq_bot.pc.approval import PendingApproval
    from qq_bot.pc.binding import Identity
    from qq_bot.pc.link import ClaimResult, SessionView
    from qq_bot.pc.protocol import ProgramInfo, RunResult

logger = logging.getLogger(__name__)

RUN_TTL_SECONDS = 30
# 一条回复里最多带出的未送达结果
MAX_CARRIED = 5
# 记下回答消息的写库时限，超时照常下发回答
REPLY_WRITE_TIMEOUT = 3.0
# 记住最近处理过的截图和绑定消息，重复到达时不再处理
RECENT_MESSAGES = 100
_ZONE = ZoneInfo("Asia/Shanghai")
_FULLWIDTH_AT = "\uff20"

UNIDENTIFIED = "认不出你的身份 这条指令没有执行"
NOT_BOUND = "你在这里还没绑定电脑 发 /pc bind 看怎么绑"
NO_JOB = "现在没有在跑的任务"
NOT_YOUR_JOB = "正在跑的任务不是在这里发起的 到发起的地方停 或在电脑上停"
HOW_TO_BIND = """在电脑客户端点 获取配对码 然后在这里发 /pc bind <配对码>
每个群和私聊要各绑一次"""
BAD_CODE = "配对码不对或已过期 在电脑上重新取一个"
TOO_MANY_GUESSES = "试得太多了 10 分钟后再来"
CANCELLED = "已取消这次绑定"
AI_DISABLED = "没有开启 AI 操作 要在电脑客户端里打开"
AI_EMPTY = "要写让 AI 做什么 /pc ai <一句话>"
AI_UNSENDABLE = "这句话里有发不出去的字符 改一下再发"
NO_REQUEST = "没有等你确认的请求"
# ``ai`` 后面整句原样交给电脑，要在按空格拆分之前认出来
_AI = re.compile(r"\s*ai(?=\s|$)", re.IGNORECASE)
HELP_TEXT = """电脑操作指令
/pc 看电脑和任务状态
/pc bind <配对码> 绑定电脑
/pc run <程序> [动作] [参数=值] [@电脑]
/pc ai [@电脑] <一句话> 让电脑上的 AI 操作桌面
/pc allow <码> 或 deny <码> 回答 AI 的询问
/pc stop [程序] [@电脑] 停任务或关掉程序
/pc shot [@电脑] 看当前屏幕 要先在电脑客户端里开启
/pc unbind <电脑>
/pc help [程序]"""

_PAST = {
    JobState.SUCCEEDED: "完成",
    JobState.FAILED: "失败",
    JobState.TIMED_OUT: "超时",
    JobState.STOPPED: "已停止",
    JobState.INTERRUPTED: "中断",
    JobState.REJECTED: "被拒绝",
    JobState.LOST: "没有记录",
}


@dataclass(frozen=True)
class PcRequest:
    identity: Identity
    message_id: str
    args: str


@dataclass(frozen=True)
class PcReply:
    """指令的回复。``text`` 是正文，为空表示不回复。

    ``earlier`` 是顺带告知的未送达结果，``carried`` 是它们的任务号。两者分开，
    合并发送被平台拒绝时可以只发正文。``image`` 非空时回复是一张截图。
    """

    text: str
    earlier: str = ""
    carried: tuple[str, ...] = ()
    image: bytes | None = field(default=None, repr=False)

    @property
    def full_text(self) -> str:
        return f"{self.earlier}\n\n{self.text}" if self.earlier else self.text


class LinkPort(Protocol):
    """``PcLink`` 中指令用到的部分。"""

    def session(self, device_id: int) -> SessionView | None: ...
    async def claim(self, code: str, ticket: PairTicket) -> ClaimResult: ...
    async def cancel_pending(self, identity: Identity, device_name: str) -> bool: ...
    async def unbind(self, binding: store.Binding) -> bool: ...
    async def run(self, binding: store.Binding, message: Run) -> RunResult: ...
    async def stop(self, binding: store.Binding, job_id: str) -> None: ...
    async def answer(self, binding: store.Binding, result: ApprovalResult) -> None: ...
    def take_approval(
        self, identity: Identity, code: str
    ) -> PendingApproval | None: ...
    def pending_approval(self, binding_id: int) -> PendingApproval | None: ...
    async def shot(self, binding: store.Binding, message: Shot) -> bytes: ...


@dataclass(frozen=True)
class _Words:
    words: list[str]
    device: str | None


def _split(args: str) -> _Words | ActionError:
    """拆出 ``@电脑``（任意位置，全角也认）。"""
    words: list[str] = []
    devices: list[str] = []
    for token in args.split():
        before, at, after = token.replace(_FULLWIDTH_AT, "@").partition("@")
        if before:
            words.append(before)
        if at:
            devices.append(after)
    if len(devices) > 1:
        return ActionError("一次只能指定一台电脑")
    if devices and not devices[0]:
        return ActionError("@ 后面要紧跟电脑名")
    return _Words(words, devices[0] if devices else None)


@dataclass(frozen=True)
class _Prompt:
    """``/pc ai`` 的参数；正文不进 repr。"""

    text: str = field(repr=False)
    device: str | None


@dataclass(frozen=True)
class _Target:
    """可以下发任务的电脑。"""

    job_id: str
    binding: store.Binding
    session: SessionView


def _split_ai(args: str) -> _Prompt | ActionError | None:
    """不是 ``ai`` 指令返回 None。只有第一个词以 ``@`` 开头时才是电脑名。"""
    match = _AI.match(args)
    if match is None:
        return None
    text = args[match.end() :].strip()
    if not text.startswith(("@", _FULLWIDTH_AT)):
        return _Prompt(text, None)
    first = text.split(maxsplit=1)[0]
    if len(first) == 1:
        return ActionError("@ 后面要紧跟电脑名")
    return _Prompt(text[len(first) :].lstrip(), first[1:])


def _bad_prompt(text: str) -> str | None:
    """超长不截断，发不出去不改写：都直接拒绝。"""
    if not text:
        return AI_EMPTY
    if len(text) > PROMPT_LIMIT:
        return f"太长了 最多 {PROMPT_LIMIT} 字 现在 {len(text)} 字"
    if "\x00" in text:
        return AI_UNSENDABLE
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return AI_UNSENDABLE
    return None


def _find(bindings: list[store.Binding], name: str) -> store.Binding | ActionError:
    """只在本人的绑定里按名字找；重名时不猜。"""
    found = [b for b in bindings if b.device.name.lower() == name.lower()]
    if len(found) == 1:
        return found[0]
    if found:
        return ActionError(f"你有多台叫 {name} 的电脑 先在电脑上移除到只剩一台")
    if not bindings:
        return ActionError(NOT_BOUND)
    names = " ".join(b.device.name for b in bindings)
    return ActionError(f"没有叫 {name} 的电脑 你的电脑有 {names}")


def _source(identity: Identity) -> Source:
    return Source(kind=identity.kind, tail=identity.tail)


def _run_message(
    binding: store.Binding,
    job_id: str,
    resolved: ResolvedAction,
    prompt: str | None = None,
) -> Run:
    return Run(
        job_id=job_id,
        program=resolved.program.name,
        action=resolved.action.name,
        params=resolved.params,
        prompt=prompt,
        expires_at=time.time() + RUN_TTL_SECONDS,
        source=_source(binding.identity),
        binding_id=binding.id,
    )


def _revoked(device: store.Device) -> str:
    return f"{device.name} 已经解绑"


def _other_job(device: store.Device) -> str:
    return f"{device.name} 正在执行其他任务 等它结束再试"


def _claim_text(result: ClaimResult, identity: Identity) -> str:
    name = result.device_name
    if result.status is ClaimStatus.PENDING:
        minutes = int(CONFIRM_TTL.total_seconds() // 60)
        return (
            f"去电脑上点确认 {minutes} 分钟内有效\n"
            f"你的标识 {identity.tail} 和电脑上显示的一致才点"
        )
    return {
        ClaimStatus.BAD_CODE: BAD_CODE,
        ClaimStatus.TOO_MANY: TOO_MANY_GUESSES,
        ClaimStatus.ALREADY_BOUND: f"{name} 已经绑过了",
        ClaimStatus.DEVICE_LIMIT: (
            f"你在这里已绑满 {store.MAX_DEVICES} 台 先解绑一台 再取新的配对码"
        ),
        ClaimStatus.BINDING_LIMIT: (
            f"{name} 的绑定太多了 先在电脑上移除几个 再取新的配对码"
        ),
        ClaimStatus.SAME_NAME: (
            f"你在这里已有一台叫 {name} 的电脑 先发 /pc unbind {name} 再取新的配对码"
        ),
    }[result.status]


def _names(programs: tuple[ProgramInfo, ...]) -> str:
    return " ".join(program.name for program in programs)


def _usage(program: ProgramInfo, device_name: str) -> list[str]:
    lines = [f"{program.title}（{device_name}）"]
    if not program.actions:
        lines.append("没有开启任何动作")
    for action in program.actions:
        if action.prompt:
            lines.append(f"{action.title} {action.description}".rstrip())
            lines.append("用法 /pc ai <一句话>")
            continue
        if needs_update(action):
            lines.append(f"{action.title} 需要更新机器人")
            continue
        lines.append(f"{action.title} {action.description}".rstrip())
        if action.instant and action.name == CLOSE_ACTION:
            lines.append(f"用法 /pc stop {program.name}")
            continue
        usage = ["用法 /pc run", program.name]
        if not action.default and len(program.actions) > 1:
            usage.append(action.name)
        usage.extend(
            f"{spec.title}=值" if spec.required else f"[{spec.title}=值]"
            for spec in action.params
        )
        lines.append(" ".join(usage))
        lines.extend(
            f"  {spec.title} {value_hint(spec)}{' 必填' if spec.required else ''}"
            for spec in action.params
        )
    return lines


class PcService:
    def __init__(
        self,
        pool: asyncpg.Pool,
        link: LinkPort,
        *,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._pool = pool
        self._link = link
        self._clock = clock
        self._recent: deque[tuple[str, str]] = deque(maxlen=RECENT_MESSAGES)

    async def handle(self, request: PcRequest) -> PcReply:
        """处理一条指令。回复发出去之后调 ``confirm``。"""
        reply = await self._reply(request)
        # 回复是纯文本，里面有客户端和用户给的文字：统一在出口处理
        return replace(
            reply, text=plain_text(reply.text), earlier=plain_text(reply.earlier)
        )

    async def _reply(self, request: PcRequest) -> PcReply:
        # 唯一入口：取不到 openid 的人不能合成同一个身份
        if not request.identity.is_complete or not request.message_id:
            logger.warning("指令缺少身份字段或消息号，已拒绝")
            return PcReply(UNIDENTIFIED)
        parsed = _split_ai(request.args) or _split(request.args)
        if isinstance(parsed, ActionError):
            return PcReply(parsed.message)
        # 解绑会级联删除任务记录，要先取；其他指令执行完再取，
        # 执行期间被移除的绑定不会再带出结果
        unbinding = (
            isinstance(parsed, _Words)
            and bool(parsed.words)
            and parsed.words[0].casefold() == "unbind"
        )
        failed = await self._failed(request.identity) if unbinding else []
        if isinstance(parsed, _Prompt):
            text = await self._ai(request, parsed)
        else:
            text = await self._dispatch(request, parsed)
        if isinstance(text, bytes):
            # 图片带不了文字，未送达的结果留到下一条指令
            return PcReply("", image=text)
        if not text:
            return PcReply(text)
        if not unbinding:
            failed = await self._failed(request.identity)
        if not failed:
            return PcReply(text)
        earlier = "\n".join(result_text(job) for job in failed)
        return PcReply(text, earlier, tuple(job.id for job in failed))

    async def confirm(self, reply: PcReply) -> None:
        for job_id in reply.carried:
            await store.set_notify_state(self._pool, job_id, store.NotifyState.SENT)

    async def _failed(self, identity: Identity) -> list[store.Job]:
        return (await store.failed_notifications(self._pool, identity))[:MAX_CARRIED]

    async def _dispatch(  # noqa: PLR0911
        self, request: PcRequest, parsed: _Words
    ) -> str | bytes:
        command = parsed.words[0].casefold() if parsed.words else ""
        rest = parsed.words[1:]
        identity = request.identity
        if command == "":
            return await self._status(identity, parsed.device)
        if command == "bind":
            return await self._bind(request, rest)
        if command == "run":
            return await self._run(request, rest, parsed.device)
        if command in ("allow", "deny"):
            return await self._answer(request, command == "allow", "".join(rest))
        if command == "stop":
            return await self._stop(request, rest, parsed.device)
        if command == "shot":
            return await self._shot(request, parsed.device)
        if command == "unbind":
            name = parsed.device or (rest[0] if rest else None)
            return await self._unbind(identity, name)
        if command == "help" and rest:
            return await self._help(identity, rest[0], parsed.device)
        return HELP_TEXT

    def _seen(self, request: PcRequest) -> bool:
        key = (request.identity.bot_id, request.message_id)
        if key in self._recent:
            return True
        self._recent.append(key)
        return False

    # ── 子指令 ────────────────────────────────────────────

    async def _bind(self, request: PcRequest, words: list[str]) -> str:
        if not words:
            return HOW_TO_BIND
        # 码只能用一次：重复到达的消息再查一遍会被算成猜错
        if self._seen(request):
            return ""
        ticket = PairTicket(request.identity, request.message_id)
        result = await self._link.claim("".join(words), ticket)
        return _claim_text(result, request.identity)

    async def _status(  # noqa: C901, PLR0912
        self, identity: Identity, name: str | None
    ) -> str:
        bindings = await store.list_bindings(self._pool, identity)
        if not bindings:
            return NOT_BOUND
        if name is not None:
            found = _find(bindings, name)
            if isinstance(found, ActionError):
                return found.message
            bindings = [found]
        jobs = await self._latest(identity)
        lines: list[str] = []
        for binding in bindings:
            device = binding.device
            session = self._link.session(device.id)
            if session is None:
                lines.append(f"{device.name} 离线{self._last_seen(device)}")
            else:
                lines.append(f"{device.name} 在线")
            job = jobs.get(binding.id)
            if session is not None:
                opened = _names(tuple(self._opened(session, binding)))
                if opened:
                    lines.append(f"  开着 {opened}")
            pending = self._link.pending_approval(binding.id)
            if await self._busy_elsewhere(binding):
                # 别的身份的任务：只说有，不说是什么
                lines.append("  正在执行其他任务")
                if job is not None and job.state.is_terminal:
                    job = None
            if job is not None:
                lines.extend(f"  {line}" for line in self._job_lines(job))
            if pending is not None:
                lines.append(
                    f"  想使用「{' '.join(pending.subject.split())}」 "
                    f"/pc allow {pending.code} 或 /pc deny {pending.code}"
                )
            if session is not None:
                usable = _names(session.programs)
                lines.append(f"  可用程序 {usable}" if usable else "  还没有添加程序")
                if session.screenshot:
                    lines.append("  可以截屏 /pc shot")
        return "\n".join(lines)

    async def _target(self, request: PcRequest, name: str | None) -> _Target | str:
        """选在线的电脑；否则返回给用户的话（重复消息是空串）。忙碌由调用方查。"""
        identity = request.identity
        job_id = store.job_id_for(identity.bot_id, request.message_id)
        # 同一条消息重复到达：不下发也不回复
        if await store.get_job(self._pool, job_id) is not None:
            return ""
        binding = await self._pick(identity, name)
        if isinstance(binding, ActionError):
            return binding.message
        device = binding.device
        session = self._link.session(device.id)
        if session is None:
            return self._offline(device)
        return _Target(job_id, binding, session)

    async def _run(  # noqa: PLR0911
        self, request: PcRequest, words: list[str], name: str | None
    ) -> str:
        target = await self._target(request, name)
        if isinstance(target, str):
            return target
        binding, session = target.binding, target.session
        device = binding.device
        if words and find_program(session.programs, words[0]) is None:
            usable = _names(session.programs)
            if not usable:
                return f"{device.name} 上还没有可用的程序 先在电脑上添加"
            return f"{device.name} 上没有 {words[0]} 可用的有 {usable}"
        resolved = resolve(session.programs, words)
        if isinstance(resolved, ActionError):
            return resolved.message
        if resolved.action.instant:
            if self._seen(request):
                return ""
            return await self._instant(request, binding, resolved)
        busy = await self._busy_text(binding)
        if busy is not None:
            return busy
        return await self._launch(binding, target.job_id, request.message_id, resolved)

    async def _ai(self, request: PcRequest, prompt: _Prompt) -> str:
        """整句原样下发给接受整句话的动作；正文不写库、不写日志。"""
        refusal = _bad_prompt(prompt.text)
        if refusal is not None:
            return refusal
        target = await self._target(request, prompt.device)
        if isinstance(target, str):
            return target
        busy = await self._busy_text(target.binding)
        if busy is not None:
            return busy
        for program in target.session.programs:
            for action in program.actions:
                if action.prompt:
                    return await self._launch(
                        target.binding,
                        target.job_id,
                        request.message_id,
                        ResolvedAction(program, action, {}),
                        prompt.text,
                    )
        return f"{target.binding.device.name} {AI_DISABLED}"

    async def _answer(self, request: PcRequest, allowed: bool, code: str) -> str:  # noqa: FBT001
        """回答询问。不是发起人、码错、过期、答过：回复逐字相同。"""
        if self._seen(request):
            return ""
        pending = self._link.take_approval(request.identity, code)
        if pending is None:
            return NO_REQUEST
        binding, device = pending.binding, pending.binding.device
        # 先记下这条消息：之后的询问和结束通知用它做被动回复
        # 写不进只影响之后的被动回复，回答本身不能因此丢掉
        try:
            await asyncio.wait_for(
                store.set_reply(
                    self._pool, pending.job_id, binding.id, request.message_id
                ),
                REPLY_WRITE_TIMEOUT,
            )
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            asyncio.TimeoutError,
        ) as error:
            logger.error("记录回答消息失败: %s", type(error).__name__)  # noqa: TRY400
        result = ApprovalResult(
            request_id=pending.request_id,
            job_id=pending.job_id,
            decision=ApprovalDecision.ALLOW if allowed else ApprovalDecision.DENY,
            source=_source(binding.identity),
        )
        try:
            await self._link.answer(binding, result)
        except DeviceOffline:
            return self._offline(device)
        except DeviceTimeout:
            return f"{device.name} 没有回应 稍后发 /pc 看结果"
        except BindingRevoked:
            return _revoked(device)
        subject = " ".join(pending.subject.split())
        return f"已允许 {subject} 只限这次任务" if allowed else f"已拒绝 {subject}"

    async def _busy_text(self, binding: store.Binding) -> str | None:
        """这台电脑不能再接任务时给用户的一句话。"""
        device = binding.device
        job = (await self._latest(binding.identity)).get(binding.id)
        if job is not None and job.state is JobState.RUNNING:
            elapsed = format_duration(self._clock() - job.created_at)
            return f"{device.name} 正在跑 {job.title} 已经 {elapsed} 要停就发 /pc stop"
        if await self._busy_elsewhere(binding):
            return _other_job(device)
        return None

    async def _instant(  # noqa: PLR0911
        self,
        request: PcRequest,
        binding: store.Binding,
        resolved: ResolvedAction,
    ) -> str:
        """即时动作：下发后直接回结果，不写任务记录。去重由调用方做。"""
        program, action = resolved.program, resolved.action
        device = binding.device
        job_id = store.job_id_for(request.identity.bot_id, request.message_id)
        message = _run_message(binding, job_id, resolved)
        try:
            result = await self._link.run(binding, message)
        except DeviceOffline:
            return self._offline(device)
        except DeviceTimeout:
            return f"{device.name} 没有回应 稍后发 /pc 看结果"
        except BindingRevoked:
            if action.name == CLOSE_ACTION:
                return _revoked(device)
            return f"{_revoked(device)} 刚才的程序可能已经启动"
        if result.message:
            return f"{device.name} {program.title} {result.message}"
        if not result.accepted:
            return f"{device.name} 没有接受这个任务"
        return f"{device.name} {program.title} {action.title}完成"

    async def _launch(  # noqa: PLR0911
        self,
        binding: store.Binding,
        job_id: str,
        origin_msg_id: str,
        resolved: ResolvedAction,
        prompt: str | None = None,
    ) -> str:
        """写任务、下发、按客户端应答组织回复。"""
        program, action = resolved.program, resolved.action
        device = binding.device
        new_job = store.NewJob(
            job_id,
            device.id,
            binding.id,
            program.name,
            program.title,
            action.name,
            resolved.params,
            origin_msg_id,
            is_ai=action.prompt,
        )
        created = await store.create_job(self._pool, new_job)
        if created is store.JobCreation.DUPLICATE:
            return ""
        if created is store.JobCreation.REVOKED:
            return _revoked(device)
        message = _run_message(binding, job_id, resolved, prompt)
        try:
            result = await self._link.run(binding, message)
        except DeviceOffline:
            # 肯定没发出：直接结掉，不让对账时再报一次“没有记录”
            await store.reject_job(self._pool, device.id, job_id, "电脑不在线")
            return self._offline(device)
        except DeviceTimeout:
            return f"{device.name} 没有回应 稍后发 /pc 看结果"
        except BindingRevoked:
            return f"{_revoked(device)} 刚才的程序可能已经启动"
        if not result.accepted:
            if result.code == BUSY_CODE:
                return _other_job(device)
            return result.message or f"{device.name} 没有接受这个任务"
        text = f"{device.name} 开始 {program.title} 完事叫你"
        return f"{text}\n{result.message}" if result.message else text

    async def _stop(  # noqa: PLR0911
        self, request: PcRequest, words: list[str], name: str | None
    ) -> str:
        identity = request.identity
        bindings = await store.list_bindings(self._pool, identity)
        if not bindings:
            return NOT_BOUND
        if name is not None:
            found = _find(bindings, name)
            if isinstance(found, ActionError):
                return found.message
            bindings = [found]
        if len(words) > 1:
            return "一次只能关一个程序"
        # 能停的任务只从本身份的记录里挑
        jobs = {
            binding_id: job
            for binding_id, job in (await self._latest(identity)).items()
            if not job.state.is_terminal
        }
        if words:
            # 任务停掉后同一条消息再到达，不能接着变成关闭程序
            if self._seen(request):
                return ""
            return await self._stop_program(request, bindings, jobs, words[0])
        busy = [binding for binding in bindings if binding.id in jobs]
        if busy:
            return await self._stop_job(busy, jobs)
        return await self._nothing_to_stop(bindings)

    async def _stop_job(
        self, busy: list[store.Binding], jobs: dict[int, store.Job]
    ) -> str:
        if len(busy) > 1:
            names = " ".join(binding.device.name for binding in busy)
            return f"你有 {len(busy)} 台电脑在跑任务 {names} 在指令后面加 @电脑名"
        [binding] = busy
        device, job = binding.device, jobs[binding.id]
        try:
            await self._link.stop(binding, job.id)
        except DeviceOffline:
            return self._offline(device)
        except DeviceTimeout:
            return f"{device.name} 没有回应 稍后发 /pc 看结果"
        except BindingRevoked:
            return _revoked(device)
        return f"已让 {device.name} 停止 {job.title}"

    async def _nothing_to_stop(self, bindings: list[store.Binding]) -> str:
        for binding in bindings:
            if await self._busy_elsewhere(binding):
                return NOT_YOUR_JOB
        opened: dict[str, None] = {}
        for binding in bindings:
            session = self._link.session(binding.device.id)
            if session is not None:
                opened.update(
                    dict.fromkeys(p.name for p in self._opened(session, binding))
                )
        if not opened:
            return NO_JOB
        return f"{NO_JOB} 开着的有 {' '.join(opened)} 要关就发 /pc stop <程序>"

    async def _stop_program(  # noqa: C901, PLR0911
        self,
        request: PcRequest,
        bindings: list[store.Binding],
        jobs: dict[int, store.Job],
        word: str,
    ) -> str:
        """先停本身份的同名任务，否则关掉在线电脑上开着的程序。"""
        key = word.casefold()
        busy = [
            binding
            for binding in bindings
            if (job := jobs.get(binding.id)) is not None
            and key in (job.program.casefold(), job.title.casefold())
        ]
        if busy:
            return await self._stop_job(busy, jobs)
        online: list[tuple[store.Binding, SessionView, ProgramInfo]] = []
        connected = False
        for binding in bindings:
            session = self._link.session(binding.device.id)
            if session is None:
                continue
            connected = True
            program = find_program(session.programs, word)
            if program is not None:
                online.append((binding, session, program))
        if not connected:
            return "\n".join(self._offline(b.device) for b in bindings)
        if not online:
            return f"没有 {word} 这个程序"
        if len(online) > 1:
            opened = [
                item
                for item in online
                if any(p.name == item[2].name for p in self._opened(item[1], item[0]))
            ]
            if len(opened) != 1:
                names = " ".join(item[0].device.name for item in online)
                return (
                    f"你有 {len(online)} 台电脑有 {online[0][2].title} {names}"
                    " 在指令后面加 @电脑名"
                )
            online = opened
        [(binding, _, program)] = online
        # 不看手里的状态：它可能晚 10 秒，由客户端现场判断
        for action in program.actions:
            if action.instant and action.name == CLOSE_ACTION:
                resolved = ResolvedAction(program, action, {})
                return await self._instant(request, binding, resolved)
        if program.running is not None:
            return (
                f"{binding.device.name} 没有开启远程关闭 {program.title}"
                " 要在电脑客户端里勾选"
            )
        if await self._busy_elsewhere(binding):
            return NOT_YOUR_JOB
        return NO_JOB

    def _opened(
        self, session: SessionView, binding: store.Binding
    ) -> list[ProgramInfo]:
        """本会话能看到的开着的程序：别的绑定启动过的一律不算。"""
        return [
            program
            for program in session.programs
            if program.running and set(program.opened_by) <= {binding.id}
        ]

    async def _shot(  # noqa: PLR0911
        self, request: PcRequest, name: str | None
    ) -> str | bytes:
        """成功返回图片，否则返回给用户的一句话（重复消息是空串）。"""
        if self._seen(request):
            return ""
        binding = await self._pick(request.identity, name)
        if isinstance(binding, ActionError):
            return binding.message
        device = binding.device
        session = self._link.session(device.id)
        if session is None:
            return self._offline(device)
        if not session.screenshot:
            return f"{device.name} 没有开启截屏 要在电脑客户端里打开"
        message = Shot(
            request_id=secrets.token_urlsafe(16),
            expires_at=time.time() + SHOT_TIMEOUT_SECONDS,
            source=_source(binding.identity),
        )
        try:
            return await self._link.shot(binding, message)
        except DeviceOffline:
            return self._offline(device)
        except DeviceTimeout:
            return f"{device.name} 没有回应 截图没拿到 稍后再试"
        except ShotBusy:
            return f"{device.name} 正在截图 稍等一下"
        except BindingRevoked:
            return _revoked(device)
        except ShotFailed as error:
            return f"{device.name} 截图失败 {error.message}".rstrip()

    async def _unbind(self, identity: Identity, name: str | None) -> str:
        if name is None:
            return "要写电脑名 /pc unbind <电脑名>"
        found = _find(await store.list_bindings(self._pool, identity), name)
        if isinstance(found, ActionError):
            if await self._link.cancel_pending(identity, name):
                return CANCELLED
            # 确认可能刚好在写库，取消不掉；写完后按正常解绑处理
            found = _find(await store.list_bindings(self._pool, identity), name)
            if isinstance(found, ActionError):
                return found.message
        return await self._remove(found)

    async def _remove(self, binding: store.Binding) -> str:
        device, identity = binding.device, binding.identity
        job = (await self._latest(identity)).get(binding.id)
        try:
            deleted = await self._link.unbind(binding)
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            asyncio.TimeoutError,
        ) as error:
            logger.error("解绑失败: %s", type(error).__name__)  # noqa: TRY400
            return f"{device.name} 解绑没有成功 稍后再试 发 /pc 确认"
        if not deleted:
            return _revoked(device)
        text = f"{device.name} 已解绑"
        if job is not None and not job.state.is_terminal:
            text += "\n正在跑的程序不会停 但不会再回报"
        if identity.kind is BindingKind.GROUP:
            text += "\n只解除了你在这个群的绑定"
        return text

    async def _help(self, identity: Identity, word: str, name: str | None) -> str:
        bindings = await store.list_bindings(self._pool, identity)
        if not bindings:
            return NOT_BOUND
        if name is not None:
            found = _find(bindings, name)
            if isinstance(found, ActionError):
                return found.message
            bindings = [found]
        lines: list[str] = []
        online = False
        for binding in bindings:
            session = self._link.session(binding.device.id)
            if session is None:
                continue
            online = True
            program = find_program(session.programs, word)
            if program is not None:
                lines.extend(_usage(program, binding.device.name))
        if lines:
            return "\n".join(lines)
        if not online:
            return "电脑不在线 暂时看不到程序的用法"
        return f"在线的电脑上没有 {word} 发 /pc 看可用的程序"

    # ── 公共 ──────────────────────────────────────────────

    async def _latest(self, identity: Identity) -> dict[int, store.Job]:
        """本身份发起的任务，按绑定号。"""
        jobs = await store.latest_jobs(self._pool, identity)
        return {job.binding_id: job for job in jobs}

    async def _busy_elsewhere(self, binding: store.Binding) -> bool:
        running = await store.running_binding(self._pool, binding.device.id)
        return running is not None and running != binding.id

    async def _pick(
        self, identity: Identity, name: str | None
    ) -> store.Binding | ActionError:
        """指定了就用指定的；只绑一台用它；多台只有一台在线用那台。"""
        bindings = await store.list_bindings(self._pool, identity)
        if not bindings:
            return ActionError(NOT_BOUND)
        if name is not None:
            return _find(bindings, name)
        if len(bindings) == 1:
            return bindings[0]
        online = [b for b in bindings if self._link.session(b.device.id) is not None]
        if len(online) == 1:
            return online[0]
        if online:
            names = " ".join(b.device.name for b in online)
            return ActionError(
                f"你有 {len(online)} 台电脑在线 {names} 在指令后面加 @电脑名"
            )
        return ActionError("\n".join(self._offline(b.device) for b in bindings))

    def _offline(self, device: store.Device) -> str:
        return f"{device.name} 不在线{self._last_seen(device)} 开机联网后再发一次"

    def _last_seen(self, device: store.Device) -> str:
        if device.last_seen_at is None:
            return ""
        seen = device.last_seen_at.astimezone(_ZONE)
        days = (self._clock().astimezone(_ZONE).date() - seen.date()).days
        if days <= 0:
            day = "今天"
        elif days == 1:
            day = "昨天"
        else:
            day = f"{seen.month} 月 {seen.day} 日"
        return f" 最后在线 {day} {seen:%H:%M}"

    def _job_lines(self, job: store.Job) -> list[str]:
        if job.state is JobState.RUNNING:
            lines = [
                f"{job.title} 跑了 {format_duration(self._clock() - job.created_at)}"
            ]
            if job.detail:
                lines.append(f"进度 {job.detail}")
            return lines
        if job.state is JobState.PENDING:
            return [f"{job.title} 已下发 还没有进度"]
        if job.is_ai:
            text = f"上次 {display_title(job)} {state_word(job)}"
            lines = [text, *terminal_stats(job)]
            # 拒绝不走结果回报，原因只能在这里看到
            if job.state is JobState.REJECTED and job.summary:
                lines.append(job.summary)
            return lines
        word = _PAST.get(job.state, job.state.value)
        if job.unverified and job.state is JobState.SUCCEEDED:
            word = UNVERIFIED
        text = f"上次 {job.title} {word}"
        if job.state in TIMED_STATES and job.finished_at is not None:
            text += f" 用时 {format_duration(job.finished_at - job.created_at)}"
        # 拒绝不走结果回报，原因只能在这里看到
        if job.state is JobState.REJECTED and job.summary:
            return [text, job.summary]
        return [text]

"""``/pc`` 指令与回复文案。

所有查询和下发都带 ``(bot_id, user_openid)``：别人的电脑和不存在的电脑
在这里没有区别。
"""

from __future__ import annotations

import secrets
import time
from collections import deque
from dataclasses import dataclass, field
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
from qq_bot.pc.binding import encode_bind_string
from qq_bot.pc.link import (
    SHOT_TIMEOUT_SECONDS,
    DeviceOffline,
    DeviceTimeout,
    ShotBusy,
    ShotFailed,
)
from qq_bot.pc.notify import TIMED_STATES, format_duration, result_text, utc_now
from qq_bot.pc.protocol import JobState, Run, Shot

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from qq_bot.pc.binding import BindingCodes, Owner
    from qq_bot.pc.link import SessionView
    from qq_bot.pc.protocol import ProgramInfo, RunResult

RUN_TTL_SECONDS = 30
# 一条回复里最多带出的未送达结果
MAX_CARRIED = 5
# 记住最近处理过的截图消息，重复到达时不再截一次
RECENT_SHOTS = 100
_ZONE = ZoneInfo("Asia/Shanghai")
_FULLWIDTH_AT = "\uff20"

PRIVATE_ONLY = "电脑操作只能私聊我用"
NOT_BOUND = "你还没绑定电脑 发 /pc bind 开始"
NO_JOB = "现在没有在跑的任务"
HELP_TEXT = """电脑操作指令
/pc 看电脑和任务状态
/pc bind 绑定电脑
/pc run <程序> [动作] [参数=值] [@电脑]
/pc stop [@电脑]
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
    owner: Owner
    is_group: bool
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
    async def run(self, device_id: int, message: Run) -> RunResult: ...
    async def stop(self, device_id: int, job_id: str) -> None: ...
    async def shot(self, device_id: int, message: Shot) -> bytes: ...
    async def drop(self, device_id: int, *, unbound: bool) -> None: ...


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


def _find_device(devices: list[store.Device], name: str) -> store.Device | ActionError:
    for device in devices:
        if device.name.lower() == name.lower():
            return device
    names = " ".join(device.name for device in devices)
    return ActionError(f"没有叫 {name} 的电脑 你的电脑有 {names}")


def _names(programs: tuple[ProgramInfo, ...]) -> str:
    return " ".join(program.name for program in programs)


def _usage(program: ProgramInfo, device_name: str) -> list[str]:
    lines = [f"{program.title}（{device_name}）"]
    if not program.actions:
        lines.append("没有开启任何动作")
    for action in program.actions:
        if needs_update(action):
            lines.append(f"{action.title} 需要更新机器人")
            continue
        lines.append(f"{action.title} {action.description}".rstrip())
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
    def __init__(  # noqa: PLR0913
        self,
        pool: asyncpg.Pool,
        link: LinkPort,
        codes: BindingCodes,
        *,
        public_address: str,
        fingerprint: str,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self._pool = pool
        self._link = link
        self._codes = codes
        self._address = public_address
        self._fingerprint = fingerprint
        self._clock = clock
        self._recent_shots: deque[tuple[str, str]] = deque(maxlen=RECENT_SHOTS)

    async def handle(self, request: PcRequest) -> PcReply:
        """处理一条指令。回复发出去之后调 ``confirm``。"""
        if request.is_group:
            return PcReply(PRIVATE_ONLY)
        # 先取未送达的结果：解绑会级联删除任务记录
        failed = (await store.failed_notifications(self._pool, request.owner))[
            :MAX_CARRIED
        ]
        text = await self._dispatch(request)
        if isinstance(text, bytes):
            # 图片带不了文字，未送达的结果留到下一条指令
            return PcReply("", image=text)
        if not text or not failed:
            return PcReply(text)
        earlier = "\n".join(result_text(job) for job in failed)
        return PcReply(text, earlier, tuple(job.id for job in failed))

    async def confirm(self, reply: PcReply) -> None:
        for job_id in reply.carried:
            await store.set_notify_state(self._pool, job_id, store.NotifyState.SENT)

    async def _dispatch(self, request: PcRequest) -> str | bytes:  # noqa: PLR0911
        parsed = _split(request.args)
        if isinstance(parsed, ActionError):
            return parsed.message
        command = parsed.words[0].casefold() if parsed.words else ""
        rest = parsed.words[1:]
        if command == "":
            return await self._status(request.owner, parsed.device)
        if command == "bind":
            return await self._bind(request)
        if command == "run":
            return await self._run(request, rest, parsed.device)
        if command == "stop":
            return await self._stop(request.owner, parsed.device)
        if command == "shot":
            return await self._shot(request, parsed.device)
        if command == "unbind":
            name = parsed.device or (rest[0] if rest else None)
            return await self._unbind(request.owner, name)
        if command == "help" and rest:
            return await self._help(request.owner, rest[0], parsed.device)
        return HELP_TEXT

    # ── 子指令 ────────────────────────────────────────────

    async def _bind(self, request: PcRequest) -> str:
        devices = await store.list_devices(self._pool, request.owner)
        # 满了也签发：同名重绑是重装，不占新名额；新名字由连接服务拒绝
        full = (
            f"已绑满 {store.MAX_DEVICES} 台 只能填已有的电脑名重装 新电脑先解绑一台\n"
            if len(devices) >= store.MAX_DEVICES
            else ""
        )
        code = self._codes.issue(request.owner, request.message_id)
        return (
            "在电脑客户端里粘贴下面这串 10 分钟内有效 只能用一次\n"
            "别人发给你的绑定串不要用 用了对方就能操作你的电脑\n"
            + full
            + encode_bind_string(self._address, self._fingerprint, code)
        )

    async def _status(self, owner: Owner, name: str | None) -> str:
        devices = await store.list_devices(self._pool, owner)
        if not devices:
            return NOT_BOUND
        if name is not None:
            found = _find_device(devices, name)
            if isinstance(found, ActionError):
                return found.message
            devices = [found]
        jobs = await self._latest(owner)
        lines: list[str] = []
        for device in devices:
            session = self._link.session(device.id)
            if session is None:
                seen = self._last_seen(device)
                lines.append(f"{device.name} 离线{seen}")
            else:
                lines.append(f"{device.name} 在线")
            job = jobs.get(device.id)
            if job is not None:
                lines.extend(f"  {line}" for line in self._job_lines(job))
            if session is not None:
                usable = _names(session.programs)
                lines.append(f"  可用程序 {usable}" if usable else "  还没有添加程序")
                if session.screenshot:
                    lines.append("  可以截屏 /pc shot")
        return "\n".join(lines)

    async def _run(  # noqa: PLR0911
        self, request: PcRequest, words: list[str], name: str | None
    ) -> str:
        owner = request.owner
        job_id = store.job_id_for(owner.bot_id, request.message_id)
        # 同一条消息重复到达：不下发也不回复
        if await store.get_job(self._pool, job_id) is not None:
            return ""
        device = await self._pick(owner, name)
        if isinstance(device, ActionError):
            return device.message
        session = self._link.session(device.id)
        if session is None:
            return self._offline(device)
        job = (await self._latest(owner)).get(device.id)
        if job is not None and job.state is JobState.RUNNING:
            elapsed = format_duration(self._clock() - job.created_at)
            return f"{device.name} 正在跑 {job.title} 已经 {elapsed} 要停就发 /pc stop"
        if words and find_program(session.programs, words[0]) is None:
            usable = _names(session.programs)
            if not usable:
                return f"{device.name} 上还没有可用的程序 先在电脑上添加"
            return f"{device.name} 上没有 {words[0]} 可用的有 {usable}"
        resolved = resolve(session.programs, words)
        if isinstance(resolved, ActionError):
            return resolved.message
        return await self._launch(device, job_id, request.message_id, resolved)

    async def _launch(
        self,
        device: store.Device,
        job_id: str,
        origin_msg_id: str,
        resolved: ResolvedAction,
    ) -> str:
        """写任务、下发、按客户端应答组织回复。"""
        program, action = resolved.program, resolved.action
        new_job = store.NewJob(
            job_id,
            device.id,
            program.name,
            program.title,
            action.name,
            resolved.params,
            origin_msg_id,
        )
        try:
            if not await store.create_job(self._pool, new_job):
                return ""
        except asyncpg.ForeignKeyViolationError:
            # 解析参数期间设备被解绑了
            return f"{device.name} 已经解绑"
        message = Run(
            job_id=job_id,
            program=program.name,
            action=action.name,
            params=resolved.params,
            expires_at=time.time() + RUN_TTL_SECONDS,
        )
        try:
            result = await self._link.run(device.id, message)
        except DeviceOffline:
            # 肯定没发出：直接结掉，不让对账时再报一次“没有记录”
            await store.reject_job(self._pool, device.id, job_id, "电脑不在线")
            return self._offline(device)
        except DeviceTimeout:
            return f"{device.name} 没有回应 稍后发 /pc 看结果"
        if not result.accepted:
            return result.message or f"{device.name} 没有接受这个任务"
        text = f"{device.name} 开始 {program.title} 完事叫你"
        return f"{text}\n{result.message}" if result.message else text

    async def _stop(self, owner: Owner, name: str | None) -> str:  # noqa: PLR0911
        devices = await store.list_devices(self._pool, owner)
        if not devices:
            return NOT_BOUND
        jobs = {
            device_id: job
            for device_id, job in (await self._latest(owner)).items()
            if not job.state.is_terminal
        }
        if name is not None:
            found = _find_device(devices, name)
            if isinstance(found, ActionError):
                return found.message
            device = found
        else:
            busy = [device for device in devices if device.id in jobs]
            if not busy:
                return NO_JOB
            if len(busy) > 1:
                names = " ".join(device.name for device in busy)
                return f"你有 {len(busy)} 台电脑在跑任务 {names} 在指令后面加 @电脑名"
            device = busy[0]
        job = jobs.get(device.id)
        if job is None:
            return NO_JOB
        try:
            await self._link.stop(device.id, job.id)
        except DeviceOffline:
            return self._offline(device)
        except DeviceTimeout:
            return f"{device.name} 没有回应 稍后发 /pc 看结果"
        return f"已让 {device.name} 停止 {job.title}"

    async def _shot(  # noqa: PLR0911
        self, request: PcRequest, name: str | None
    ) -> str | bytes:
        """成功返回图片，否则返回给用户的一句话（重复消息是空串）。"""
        key = (request.owner.bot_id, request.message_id)
        if key in self._recent_shots:
            return ""
        self._recent_shots.append(key)
        device = await self._pick(request.owner, name)
        if isinstance(device, ActionError):
            return device.message
        session = self._link.session(device.id)
        if session is None:
            return self._offline(device)
        if not session.screenshot:
            return f"{device.name} 没有开启截屏 要在电脑客户端里打开"
        message = Shot(
            request_id=secrets.token_urlsafe(16),
            expires_at=time.time() + SHOT_TIMEOUT_SECONDS,
        )
        try:
            return await self._link.shot(device.id, message)
        except DeviceOffline:
            return self._offline(device)
        except DeviceTimeout:
            return f"{device.name} 没有回应 截图没拿到 稍后再试"
        except ShotBusy:
            return f"{device.name} 上一张截图还没传完 稍等一下"
        except ShotFailed as error:
            return f"{device.name} 截图失败 {error.message}".rstrip()

    async def _unbind(self, owner: Owner, name: str | None) -> str:
        if name is None:
            return "要写电脑名 /pc unbind <电脑名>"
        devices = await store.list_devices(self._pool, owner)
        if not devices:
            return NOT_BOUND
        found = _find_device(devices, name)
        if isinstance(found, ActionError):
            return found.message
        job = (await self._latest(owner)).get(found.id)
        deleted = await store.delete_device(self._pool, owner, found.name)
        if deleted is None:
            return f"{found.name} 已经解绑"
        await self._link.drop(deleted.id, unbound=True)
        text = f"{deleted.name} 已解绑"
        if job is not None and not job.state.is_terminal:
            text += "\n正在跑的程序不会停 但不会再回报"
        return text

    async def _help(self, owner: Owner, word: str, name: str | None) -> str:
        devices = await store.list_devices(self._pool, owner)
        if not devices:
            return NOT_BOUND
        if name is not None:
            found = _find_device(devices, name)
            if isinstance(found, ActionError):
                return found.message
            devices = [found]
        lines: list[str] = []
        online = False
        for device in devices:
            session = self._link.session(device.id)
            if session is None:
                continue
            online = True
            program = find_program(session.programs, word)
            if program is not None:
                lines.extend(_usage(program, device.name))
        if lines:
            return "\n".join(lines)
        if not online:
            return "电脑不在线 暂时看不到程序的用法"
        return f"在线的电脑上没有 {word} 发 /pc 看可用的程序"

    # ── 公共 ──────────────────────────────────────────────

    async def _latest(self, owner: Owner) -> dict[int, store.Job]:
        jobs = await store.latest_jobs(self._pool, owner)
        return {job.device_id: job for job in jobs}

    async def _pick(self, owner: Owner, name: str | None) -> store.Device | ActionError:
        """指定了就用指定的；只绑一台用它；多台只有一台在线用那台。"""
        devices = await store.list_devices(self._pool, owner)
        if not devices:
            return ActionError(NOT_BOUND)
        if name is not None:
            return _find_device(devices, name)
        if len(devices) == 1:
            return devices[0]
        online = [d for d in devices if self._link.session(d.id) is not None]
        if len(online) == 1:
            return online[0]
        if online:
            names = " ".join(device.name for device in online)
            return ActionError(
                f"你有 {len(online)} 台电脑在线 {names} 在指令后面加 @电脑名"
            )
        return ActionError("\n".join(self._offline(device) for device in devices))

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
        text = f"上次 {job.title} {_PAST.get(job.state, job.state.value)}"
        if job.state in TIMED_STATES and job.finished_at is not None:
            text += f" 用时 {format_duration(job.finished_at - job.created_at)}"
        # 拒绝不走结果回报，原因只能在这里看到
        if job.state is JobState.REJECTED and job.summary:
            return [text, job.summary]
        return [text]

"""``/pc`` 指令：真实 PostgreSQL + 假连接服务；隔离用例另走真实 TLS 连接。"""

# ruff: noqa: RUF001 —— 断言里要写出全角字符

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import cast

import asyncpg
import pytest
from test_pc_link import (
    TIMEOUT,
    _chunk,
    _expect,
    _image,
    _online,
    _recv,
    _serving,
    _silent,
)
from test_pc_link import _device as _pc_device

from qq_bot.pc import service as service_module
from qq_bot.pc import store
from qq_bot.pc.approval import PendingApproval
from qq_bot.pc.binding import Identity, hash_secret
from qq_bot.pc.link import (
    SHOT_TIMEOUT_SECONDS,
    BindingRevoked,
    ClaimResult,
    ClaimStatus,
    DeviceOffline,
    DeviceTimeout,
    ForeignJob,
    SessionView,
    ShotBusy,
    ShotFailed,
)
from qq_bot.pc.notify import plain_text
from qq_bot.pc.protocol import (
    ActionInfo,
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResult,
    BindConfirm,
    BindingKind,
    BindPending,
    BindResult,
    JobReport,
    JobState,
    PairCode,
    PairRequest,
    ProgramInfo,
    Run,
    RunResult,
    Shot,
    Source,
    Stop,
)
from qq_bot.pc.service import (
    AI_DISABLED,
    BAD_CODE,
    CANCELLED,
    HELP_TEXT,
    HOW_TO_BIND,
    NO_JOB,
    NO_REQUEST,
    NOT_BOUND,
    NOT_YOUR_JOB,
    TOO_MANY_GUESSES,
    UNIDENTIFIED,
    PcReply,
    PcRequest,
    PcService,
)

ALICE = Identity("bot1", "", "alice-openid")
BOB = Identity("bot1", "", "bob-openid")
ALICE_G1 = Identity("bot1", "group-openid-one", "alice-openid")
ALICE_G2 = Identity("bot1", "group-openid-two", "alice-openid")
BOB_G1 = Identity("bot1", "group-openid-one", "bob-openid")
START = ActionInfo(name="start", title="开始", description="跑一遍", default=True)
PROGRAM = ProgramInfo(
    name="demo", title="示例任务", ready=True, note="", actions=[START]
)


@dataclass
class _Link:
    """假连接服务；下发类方法记下绑定。"""

    pool: asyncpg.Pool | None = None
    online: set[int] = field(default_factory=set)
    result: RunResult | None = None
    failure: Exception | None = None
    runs: list[tuple[store.Binding, Run]] = field(default_factory=list)
    stops: list[tuple[store.Binding, str]] = field(default_factory=list)
    unbinds: list[store.Binding] = field(default_factory=list)
    screenshot: set[int] = field(default_factory=set)
    shots: list[tuple[store.Binding, Shot]] = field(default_factory=list)
    claims: list[tuple[str, Identity, str]] = field(default_factory=list)
    claim_result: ClaimResult = field(
        default_factory=lambda: ClaimResult(ClaimStatus.BAD_CODE, "")
    )
    cancels: list[tuple[Identity, str]] = field(default_factory=list)
    cancelled: bool = False
    programs: dict[int, tuple[ProgramInfo, ...]] = field(default_factory=dict)
    approvals: list[PendingApproval] = field(default_factory=list)
    answers: list[tuple[store.Binding, ApprovalResult]] = field(default_factory=list)

    def take_approval(self, identity: Identity, code: str) -> PendingApproval | None:
        for pending in self.approvals:
            if pending.binding.identity == identity and pending.code == code:
                self.approvals.remove(pending)
                return pending
        return None

    def pending_approval(self, binding_id: int) -> PendingApproval | None:
        return next((p for p in self.approvals if p.binding.id == binding_id), None)

    async def answer(self, binding: store.Binding, result: ApprovalResult) -> None:
        self.answers.append((binding, result))
        if self.failure is not None:
            raise self.failure

    def session(self, device_id: int) -> SessionView | None:
        if device_id not in self.online:
            return None
        programs = self.programs.get(device_id, (PROGRAM,))
        return SessionView(programs, 0.0, device_id in self.screenshot)

    async def claim(self, code, ticket) -> ClaimResult:
        self.claims.append((code, ticket.identity, ticket.origin_msg_id))
        return self.claim_result

    async def cancel_pending(self, identity: Identity, device_name: str) -> bool:
        self.cancels.append((identity, device_name))
        return self.cancelled

    async def unbind(self, binding: store.Binding) -> bool:
        if self.failure is not None:
            raise self.failure
        self.unbinds.append(binding)
        assert self.pool is not None
        return await store.delete_binding(self.pool, binding.id, binding.identity)

    async def run(self, binding: store.Binding, message: Run) -> RunResult:
        self.runs.append((binding, message))
        if self.failure is not None:
            raise self.failure
        return self.result or RunResult(
            job_id=message.job_id, accepted=True, message=""
        )

    async def stop(self, binding: store.Binding, job_id: str) -> None:
        self.stops.append((binding, job_id))
        if self.failure is not None:
            raise self.failure

    async def shot(self, binding: store.Binding, message: Shot) -> bytes:
        self.shots.append((binding, message))
        if self.failure is not None:
            raise self.failure
        return b"jpeg-bytes"


class _Chat:
    def __init__(self, pool, link) -> None:
        if isinstance(link, _Link):
            link.pool = pool
        self.service = PcService(pool, link)
        self._count = 0

    async def send(
        self, args: str, who: Identity = ALICE, *, message_id: str | None = None
    ) -> str:
        self._count += 1
        reply = await self.service.handle(
            PcRequest(who, message_id or f"m{self._count}", args)
        )
        await self.service.confirm(reply)
        return reply.full_text


async def _device(pool, name: str = "台式机", *owners: Identity) -> store.Device:
    """登记一台电脑并绑给 ``owners``（默认 ALICE）。"""
    device = await store.register_device(pool, name, hash_secret("t-" + name))
    assert device is not None
    for owner in owners or (ALICE,):
        await _bind(pool, device, owner)
    return device


async def _bind(pool, device: store.Device, who: Identity) -> store.Binding:
    binding = await store.add_binding(pool, device.id, who)
    assert isinstance(binding, store.Binding)
    return binding


async def _job(pool, job_id: str, who: Identity = ALICE) -> store.Binding:
    [binding] = await store.list_bindings(pool, who)
    created = await store.create_job(
        pool,
        store.NewJob(
            job_id,
            binding.device.id,
            binding.id,
            "demo",
            "示例任务",
            "start",
            {},
            "m",
        ),
    )
    assert created is store.JobCreation.CREATED
    return binding


async def _job_count(pool) -> int:
    return await pool.fetchval("SELECT count(*) FROM pc_jobs")


def _report(job_id: str, seq: int, state: JobState, **kw) -> JobReport:
    return JobReport(
        job_id=job_id,
        program="demo",
        action="start",
        state=state,
        seq=seq,
        started_at=0.0,
        **kw,
    )


async def _apply(pool, device, job_id: str, seq: int, state: JobState, **kw):
    return await store.apply_report(pool, device.id, _report(job_id, seq, state, **kw))


@pytest.mark.parametrize(
    ("who", "message_id"),
    [
        (Identity("", "", "alice-openid"), "m"),
        (Identity("bot1", "", ""), "m"),
        (Identity("bot1", "group-openid-one", ""), "m"),
        (ALICE, ""),
    ],
)
async def test_a13_incomplete_request_touches_nothing(who, message_id) -> None:
    # 连接池是 object()：任何查库都会出错
    link = _Link()
    service = PcService(cast("asyncpg.Pool", object()), link)
    for args in ("", "run demo", "stop", "shot", "bind CODE", "unbind x", "help x"):
        reply = await service.handle(PcRequest(who, message_id, args))
        assert reply == PcReply(UNIDENTIFIED)
    assert not (link.runs or link.stops or link.shots or link.claims or link.cancels)


async def test_unbound_user(db) -> None:
    chat = _Chat(db, _Link())
    for args in ("", "run demo", "stop", "shot", "unbind x", "help demo"):
        assert await chat.send(args) == NOT_BOUND
    assert await chat.send("help") == plain_text(HELP_TEXT)
    assert await chat.send("whatever") == plain_text(HELP_TEXT)


async def test_bind_without_code(db) -> None:
    link = _Link()
    assert await _Chat(db, link).send("bind") == plain_text(HOW_TO_BIND)
    assert link.claims == []


@pytest.mark.parametrize(
    ("status", "text"),
    [
        (
            ClaimStatus.PENDING,
            "去电脑上点确认 2 分钟内有效\n你的标识 openid 和电脑上显示的一致才点",
        ),
        (ClaimStatus.BAD_CODE, BAD_CODE),
        (ClaimStatus.TOO_MANY, TOO_MANY_GUESSES),
        (ClaimStatus.ALREADY_BOUND, "台式机 已经绑过了"),
        (
            ClaimStatus.DEVICE_LIMIT,
            "你在这里已绑满 5 台 先解绑一台 再取新的配对码",
        ),
        (
            ClaimStatus.BINDING_LIMIT,
            "台式机 的绑定太多了 先在电脑上移除几个 再取新的配对码",
        ),
        (
            ClaimStatus.SAME_NAME,
            "你在这里已有一台叫 台式机 的电脑 先发 /pc unbind 台式机 再取新的配对码",
        ),
    ],
)
async def test_bind_replies(db, status, text) -> None:
    link = _Link(claim_result=ClaimResult(status, "台式机"))
    chat = _Chat(db, link)
    assert await chat.send("bind k7m4 qx2p", ALICE_G1, message_id="b") == text
    assert link.claims == [("k7m4qx2p", ALICE_G1, "b")]
    # 重复到达的消息不再查码，也不算猜错
    assert await chat.send("bind k7m4 qx2p", ALICE_G1, message_id="b") == ""
    assert len(link.claims) == 1


async def test_run_accepted_with_notice(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    assert await chat.send("run demo") == "台式机 开始 示例任务 完事叫你"
    ((binding, message),) = link.runs
    assert (binding.device.id, binding.identity) == (device.id, ALICE)
    assert (message.program, message.action, message.params) == ("demo", "start", {})
    assert message.source == Source(kind=BindingKind.PRIVATE, tail="openid")
    link.result = RunResult(job_id="x", accepted=True, message="记得关更新")
    assert await chat.send("run 示例任务") == (
        "台式机 开始 示例任务 完事叫你\n记得关更新"
    )


async def test_duplicate_message_is_silent(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    await chat.send("run demo", message_id="same")
    assert await chat.send("run demo", message_id="same") == ""
    assert len(link.runs) == 1


async def test_run_rejected_and_no_response(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    link.result = RunResult(job_id="x", accepted=False, message="电脑锁屏了")
    assert await chat.send("run demo") == "电脑锁屏了"
    link.result = RunResult(
        job_id="x", accepted=False, code="busy", message="别人的任务名"
    )
    assert await chat.send("run demo") == "台式机 正在执行其他任务 等它结束再试"
    link.failure = DeviceTimeout()
    assert await chat.send("run demo") == "台式机 没有回应 稍后发 /pc 看结果"
    link.failure = BindingRevoked()
    assert await chat.send("run demo") == ("台式机 已经解绑 刚才的程序可能已经启动")


async def test_offline_writes_no_job(db) -> None:
    await _device(db)
    link = _Link()
    text = await _Chat(db, link).send("run demo")
    assert text.startswith("台式机 不在线 最后在线 今天 ")
    assert text.endswith(" 开机联网后再发一次")
    assert await _job_count(db) == 0
    assert link.runs == []


async def test_offline_between_check_and_send(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id}, failure=DeviceOffline())
    assert "不在线" in await _Chat(db, link).send("run demo")
    assert await store.undelivered(db, ALICE.bot_id) == []
    (job,) = await store.latest_jobs(db, ALICE)
    assert job.state is JobState.REJECTED


async def test_unbound_while_parsing(db, monkeypatch) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    create = store.create_job

    async def unbind_first(pool, job):
        assert await store.delete_binding(pool, job.binding_id, ALICE)
        return await create(pool, job)

    monkeypatch.setattr(store, "create_job", unbind_first)
    assert await _Chat(db, link).send("run demo") == "台式机 已经解绑"
    assert link.runs == []


async def test_only_created_jobs_are_sent(db, monkeypatch) -> None:
    device = await _device(db)
    link = _Link(online={device.id})

    async def duplicate(*_args: object) -> store.JobCreation:
        return store.JobCreation.DUPLICATE

    monkeypatch.setattr(store, "create_job", duplicate)
    assert await _Chat(db, link).send("run demo") == ""
    assert link.runs == []


async def test_unknown_program_and_action(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    assert await chat.send("run xx") == "台式机 上没有 xx 可用的有 demo"
    assert "没有 wipe 这个动作" in await chat.send("run demo wipe")
    assert link.runs == []
    assert await _job_count(db) == 0


async def test_device_selection(db) -> None:
    first = await _device(db)
    second = await _device(db, "笔记本")
    link = _Link()
    chat = _Chat(db, link)
    assert (await chat.send("run demo")).count("不在线") == 2
    link.online = {second.id}
    assert (await chat.send("run demo")).startswith("笔记本 开始")
    link.online = {first.id, second.id}
    assert await chat.send("run demo") == (
        "你有 2 台电脑在线 台式机 笔记本 在指令后面加 @电脑名"
    )
    for args in ("run demo @台式机", "@台式机 run demo", "run \uff20台式机 demo"):
        assert (await chat.send(args)).startswith("台式机 开始")
    assert await chat.send("run demo @台式机 @笔记本") == "一次只能指定一台电脑"
    assert await chat.send("run demo @") == "@ 后面要紧跟电脑名"


async def test_duplicate_names_are_not_guessed(db, monkeypatch) -> None:
    device = await _device(db)
    [binding] = await store.list_bindings(db, ALICE)

    async def twice(*_args: object) -> list[store.Binding]:
        return [binding, binding]

    monkeypatch.setattr(store, "list_bindings", twice)
    link = _Link(online={device.id}, screenshot={device.id})
    chat = _Chat(db, link)
    for args in ("run demo @台式机", "shot @台式机", "unbind 台式机"):
        assert "多台叫 台式机" in await chat.send(args)
    assert not (link.runs or link.shots or link.unbinds)


async def test_other_users_device_looks_missing(db) -> None:
    await _device(db, "私人电脑", BOB)
    mine = await _device(db)
    link = _Link(online={mine.id})
    chat = _Chat(db, link)
    for command in ("run demo @{}", "stop @{}", "shot @{}", "unbind {}", "@{}"):
        theirs = await chat.send(command.format("私人电脑"))
        missing = await chat.send(command.format("不存在的"))
        assert theirs == missing.replace("不存在的", "私人电脑")
    assert not (link.runs or link.stops or link.shots or link.unbinds)
    assert len(await store.list_bindings(db, BOB)) == 1


async def test_busy_status_and_stop(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    assert await chat.send("stop") == NO_JOB
    await chat.send("run demo", message_id="first")
    job_id = store.job_id_for(ALICE.bot_id, "first")
    await _apply(db, device, job_id, 1, JobState.RUNNING, detail="第一步")
    busy = await chat.send("run demo")
    assert busy.startswith("台式机 正在跑 示例任务 已经 ")
    assert busy.endswith("要停就发 /pc stop")
    assert await chat.send("") == (
        "台式机 在线\n  示例任务 跑了 不到 1 分钟\n  进度 第一步\n  可用程序 demo"
    )
    assert await chat.send("stop") == "已让 台式机 停止 示例任务"
    assert [(b.identity, j) for b, j in link.stops] == [(ALICE, job_id)]
    link.failure = DeviceTimeout()
    assert await chat.send("stop") == "台式机 没有回应 稍后发 /pc 看结果"


async def test_a14_other_identity_sees_only_that_it_is_busy(db) -> None:
    device = await _device(db, "台式机", ALICE_G1, ALICE_G2)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    await chat.send("run demo", ALICE_G1, message_id="first")
    job_id = store.job_id_for(ALICE.bot_id, "first")
    await _apply(db, device, job_id, 1, JobState.RUNNING, detail="第一步")
    assert await chat.send("", ALICE_G2) == (
        "台式机 在线\n  正在执行其他任务\n  可用程序 demo"
    )
    assert await chat.send("run demo", ALICE_G2) == (
        "台式机 正在执行其他任务 等它结束再试"
    )
    for args in ("stop", "stop @台式机"):
        assert await chat.send(args, ALICE_G2) == NOT_YOUR_JOB
    assert link.stops == []
    assert len(link.runs) == 1


async def test_stop_needs_name_when_two_busy(db) -> None:
    first = await _device(db)
    second = await _device(db, "笔记本")
    link = _Link(online={first.id, second.id})
    chat = _Chat(db, link)
    await chat.send("run demo @台式机")
    await chat.send("run demo @笔记本")
    assert await chat.send("stop") == (
        "你有 2 台电脑在跑任务 台式机 笔记本 在指令后面加 @电脑名"
    )
    assert await chat.send("stop @笔记本") == "已让 笔记本 停止 示例任务"


async def test_status_of_offline_device_shows_last_job(db) -> None:
    device = await _device(db)
    chat = _Chat(db, _Link())
    await _job(db, "j1")
    await _apply(db, device, "j1", 1, JobState.SUCCEEDED)
    await store.set_notify_state(db, "j1", store.NotifyState.SENT)
    text = await chat.send("")
    assert text.startswith("台式机 离线 最后在线 今天 ")
    assert "  上次 示例任务 完成 用时 不到 1 分钟" in text


async def test_help_of_program(db) -> None:
    device = await _device(db)
    chat = _Chat(db, _Link(online={device.id}))
    assert await chat.send("help demo") == (
        "示例任务（台式机）\n开始 跑一遍\n用法 /pc run demo"
    )
    assert "没有 xx" in await chat.send("help xx")


async def test_unbind(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    await chat.send("run demo")
    assert await chat.send("unbind") == "要写电脑名 /pc unbind \uff1c电脑名\uff1e"
    assert await chat.send("unbind 台式机") == (
        "台式机 已解绑\n正在跑的程序不会停 但不会再回报"
    )
    assert [b.device.id for b in link.unbinds] == [device.id]
    assert await store.list_bindings(db, ALICE) == []
    assert await chat.send("unbind 台式机") == NOT_BOUND


async def test_g1_group_unbind_leaves_other_identities(db) -> None:
    await _device(db, "台式机", ALICE_G1, ALICE_G2, ALICE)
    chat = _Chat(db, _Link())
    assert await chat.send("unbind 台式机", ALICE_G1) == (
        "台式机 已解绑\n只解除了你在这个群的绑定"
    )
    assert await store.list_bindings(db, ALICE_G1) == []
    for who in (ALICE_G2, ALICE):
        assert len(await store.list_bindings(db, who)) == 1


async def test_g9_unbind_cancels_own_pending(db) -> None:
    link = _Link(cancelled=True)
    assert await _Chat(db, link).send("unbind 台式机") == CANCELLED
    assert link.cancels == [(ALICE, "台式机")]


async def test_unbind_while_confirmation_is_being_written(db) -> None:
    """取消不掉是因为确认正在写库：再查一次，按正常解绑处理。"""
    device = await store.register_device(db, "台式机", hash_secret("t"))
    assert device is not None

    class _Writing(_Link):
        async def cancel_pending(
            self,
            identity: Identity,
            device_name: str,  # noqa: ARG002
        ) -> bool:
            await _bind(db, device, identity)
            return False

    link = _Writing()
    assert await _Chat(db, link).send("unbind 台式机") == "台式机 已解绑"
    assert len(link.unbinds) == 1
    assert await store.list_bindings(db, ALICE) == []


@pytest.mark.parametrize(
    "failure", [OSError(), TimeoutError(), asyncpg.InterfaceError("x")]
)
async def test_g13_unbind_failure_is_not_reported_as_done(db, failure) -> None:
    await _device(db)
    chat = _Chat(db, _Link(failure=failure))
    assert await chat.send("unbind 台式机") == (
        "台式机 解绑没有成功 稍后再试 发 /pc 确认"
    )
    assert len(await store.list_bindings(db, ALICE)) == 1


async def test_failed_result_is_carried_once(db) -> None:
    device = await _device(db, "台式机", ALICE_G1, ALICE_G2)
    await _job(db, "j1", ALICE_G1)
    await _apply(db, device, "j1", 1, JobState.FAILED, summary="出错了")
    await store.set_notify_state(db, "j1", store.NotifyState.FAILED)
    chat = _Chat(db, _Link())
    for other in (ALICE_G2, ALICE, BOB_G1):
        assert await chat.send("help", other) == plain_text(HELP_TEXT)
    first = await chat.send("help", ALICE_G1)
    assert first == f"台式机 示例任务 没跑完\n出错了\n\n{plain_text(HELP_TEXT)}"
    assert await chat.send("help", ALICE_G1) == plain_text(HELP_TEXT)


async def test_g8_chat_unbind_carries_the_result_once(db) -> None:
    device = await _device(db)
    await _job(db, "j1")
    await _apply(db, device, "j1", 1, JobState.FAILED)
    await store.set_notify_state(db, "j1", store.NotifyState.FAILED)
    assert await _Chat(db, _Link()).send("unbind 台式机") == (
        "台式机 示例任务 没跑完\n\n台式机 已解绑"
    )


async def test_result_of_binding_removed_during_command_is_dropped(db) -> None:
    device = await _device(db)
    binding = await _job(db, "j1")
    await _apply(db, device, "j1", 1, JobState.FAILED)
    await store.set_notify_state(db, "j1", store.NotifyState.FAILED)

    class _Removing(_Link):
        async def claim(self, code, ticket) -> ClaimResult:
            assert await store.delete_device_binding(db, binding.id, device.id)
            return await super().claim(code, ticket)

    assert await _Chat(db, _Removing()).send("bind x") == BAD_CODE


async def test_carried_result_waits_for_successful_reply(db) -> None:
    device = await _device(db)
    await _job(db, "j1")
    await _apply(db, device, "j1", 1, JobState.FAILED)
    await store.set_notify_state(db, "j1", store.NotifyState.FAILED)
    service = _Chat(db, _Link()).service
    request = PcRequest(ALICE, "x", "help")
    assert (await service.handle(request)).carried == ("j1",)
    # 回复没发出去就不确认，下次还能看到
    assert (await service.handle(request)).carried == ("j1",)


async def test_rejected_job_shows_reason(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    await chat.send("run demo", message_id="r")
    job_id = store.job_id_for(ALICE.bot_id, "r")
    await store.reject_job(db, device.id, job_id, "电脑锁屏了")
    assert "  上次 示例任务 被拒绝\n  电脑锁屏了" in await chat.send("")


async def test_shot_returns_image(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id}, screenshot={device.id})
    chat = _Chat(db, link)
    request = PcRequest(ALICE, "same", "shot")
    reply = await chat.service.handle(request)
    assert (reply.image, reply.text) == (b"jpeg-bytes", "")
    assert "jpeg" not in repr(reply)
    ((binding, message),) = link.shots
    assert binding.device.id == device.id
    assert message.source == Source(kind=BindingKind.PRIVATE, tail="openid")
    assert message.expires_at > time.time()
    # 同一条消息重复到达不再截
    assert await chat.service.handle(request) == PcReply("")
    assert len(link.shots) == 1


async def test_shot_expires_with_the_shot_timeout(db) -> None:
    # 服务端 shot_timeout 之后就放弃，截图请求的有效期不能比它长
    device = await _device(db)
    link = _Link(online={device.id}, screenshot={device.id})
    await _Chat(db, link).send("shot")
    ((_, message),) = link.shots
    remaining = message.expires_at - time.time()
    assert SHOT_TIMEOUT_SECONDS - 5 < remaining <= SHOT_TIMEOUT_SECONDS


async def test_shot_is_refused_without_a_request(db) -> None:
    chat = _Chat(db, _Link())
    assert await chat.send("shot") == NOT_BOUND
    device = await _device(db)
    link = _Link()
    chat = _Chat(db, link)
    assert (await chat.send("shot")).startswith("台式机 不在线")
    assert "没有叫" in await chat.send("shot @别的")
    assert await chat.send("shot", BOB) == NOT_BOUND
    link.online.add(device.id)
    assert await chat.send("shot") == "台式机 没有开启截屏 要在电脑客户端里打开"
    assert link.shots == []
    assert "截屏" not in await chat.send("")
    link.screenshot.add(device.id)
    assert "可以截屏 /pc shot" in await chat.send("")
    other = await _device(db, "笔记本")
    link.online.add(other.id)
    assert "@电脑名" in await chat.send("shot")
    assert link.shots == []


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (DeviceTimeout(), "台式机 没有回应 截图没拿到 稍后再试"),
        (ShotBusy(), "台式机 正在截图 稍等一下"),
        (BindingRevoked(), "台式机 已经解绑"),
        (ShotFailed("电脑锁屏了"), "台式机 截图失败 电脑锁屏了"),
        (ShotFailed(""), "台式机 截图失败"),
    ],
)
async def test_shot_failures(db, failure, text) -> None:
    device = await _device(db)
    link = _Link(online={device.id}, screenshot={device.id}, failure=failure)
    assert await _Chat(db, link).send("shot") == text


# ── 通用程序：即时动作与开着的状态 ─────────────────────────

LAUNCH = ActionInfo(
    name="start", title="启动", description="", default=True, instant=True
)
CLOSE = ActionInfo(
    name="close", title="关闭", description="关掉它", default=False, instant=True
)
AALC = ProgramInfo(name="aalc", title="AALC", ready=True, note="", actions=[START])


def _app(
    *,
    running: bool | None = False,
    opened_by: tuple[int, ...] = (),
    close: bool = True,
) -> ProgramInfo:
    return ProgramInfo(
        name="process",
        title="Limbus",
        ready=True,
        note="",
        actions=[LAUNCH, CLOSE] if close else [LAUNCH],
        running=running,
        opened_by=list(opened_by),
    )


async def _pc(pool, *programs: ProgramInfo) -> tuple[store.Device, _Link]:
    device = await _device(pool)
    return device, _Link(online={device.id}, programs={device.id: programs})


async def test_instant_run_writes_no_job(db) -> None:
    device, link = await _pc(db, _app())
    link.result = RunResult(job_id="x", accepted=True, message="已启动")
    chat = _Chat(db, link)
    assert await chat.send("run process", message_id="same") == "台式机 Limbus 已启动"
    ((binding, message),) = link.runs
    assert message.binding_id == binding.id
    assert message.job_id == store.job_id_for(ALICE.bot_id, "same")
    assert (message.program, message.action) == ("process", "start")
    assert await _job_count(db) == 0
    assert await chat.send("run process", message_id="same") == ""
    assert len(link.runs) == 1
    assert device.id == binding.device.id


async def test_run_without_action_never_closes(db) -> None:
    only_close = ProgramInfo(
        name="process",
        title="Limbus",
        ready=True,
        note="",
        actions=[CLOSE],
        running=True,
    )
    _, link = await _pc(db, only_close)
    link.result = RunResult(job_id="x", accepted=True, message="")
    chat = _Chat(db, link)
    assert await chat.send("run process") == "process 要关掉它请发 /pc stop process"
    assert link.runs == []
    assert await chat.send("run process close") == "台式机 Limbus 关闭完成"
    ((_, message),) = link.runs
    assert (message.program, message.action) == ("process", "close")


@pytest.mark.parametrize("who", [ALICE_G1, ALICE_G2], ids=["mine", "others"])
async def test_instant_run_ignores_busy(db, who) -> None:
    device = await _device(db, "台式机", ALICE_G1, ALICE_G2)
    link = _Link(online={device.id}, programs={device.id: (_app(), AALC)})
    chat = _Chat(db, link)
    await chat.send("run aalc", ALICE_G1, message_id="first")
    job_id = store.job_id_for(ALICE.bot_id, "first")
    await _apply(db, device, job_id, 1, JobState.RUNNING)
    await chat.send("run process", who)
    assert [m.program for _, m in link.runs] == ["aalc", "process"]
    busy = await chat.send("run aalc", who)
    assert "正在跑" in busy or "正在执行其他任务" in busy
    assert len(link.runs) == 2
    assert await _job_count(db) == 1


@pytest.mark.parametrize(
    ("args", "failure", "result", "text"),
    [
        (
            "run process",
            None,
            RunResult(job_id="x", accepted=False, message="没找到程序"),
            "台式机 Limbus 没找到程序",
        ),
        (
            "run process",
            None,
            RunResult(job_id="x", accepted=False, message=""),
            "台式机 没有接受这个任务",
        ),
        ("run process", DeviceTimeout(), None, "台式机 没有回应 稍后发 /pc 看结果"),
        (
            "run process",
            BindingRevoked(),
            None,
            "台式机 已经解绑 刚才的程序可能已经启动",
        ),
        ("stop process", BindingRevoked(), None, "台式机 已经解绑"),
        ("run process", DeviceOffline(), None, "台式机 不在线"),
        ("stop process", DeviceOffline(), None, "台式机 不在线"),
    ],
)
async def test_instant_failures_write_no_job(db, args, failure, result, text) -> None:
    _, link = await _pc(db, _app())
    link.failure, link.result = failure, result
    reply = await _Chat(db, link).send(args)
    if isinstance(failure, DeviceOffline):
        assert reply.startswith(text)
    else:
        assert reply == text
    assert await _job_count(db) == 0


@pytest.mark.parametrize("running", [True, False, None])
async def test_status_lists_open_programs(db, running) -> None:
    _, link = await _pc(db, _app(running=running))
    line = "  开着 process\n" if running else ""
    assert await _Chat(db, link).send("") == (f"台式机 在线\n{line}  可用程序 process")


@pytest.mark.parametrize(
    ("owners", "visible"),
    [("none", True), ("mine", True), ("other", False), ("both", False)],
)
async def test_status_hides_programs_opened_by_others(db, owners, visible) -> None:
    device = await _device(db, "台式机", ALICE_G1, ALICE_G2)
    [mine] = await store.list_bindings(db, ALICE_G1)
    [other] = await store.list_bindings(db, ALICE_G2)
    opened_by = {
        "none": (),
        "mine": (mine.id,),
        "other": (other.id,),
        "both": (mine.id, other.id),
    }[owners]
    link = _Link(
        online={device.id},
        programs={device.id: (_app(running=True, opened_by=opened_by),)},
    )
    chat = _Chat(db, link)
    seen = await chat.send("", ALICE_G1)
    stop = await chat.send("stop", ALICE_G1)
    link.programs[device.id] = (_app(running=False),)
    closed = await chat.send("", ALICE_G1)
    if visible:
        assert "  开着 process" in seen
        assert stop == plain_text(
            "现在没有在跑的任务 开着的有 process 要关就发 /pc stop <程序>"
        )
    else:
        assert seen == closed
        assert stop == NO_JOB


async def test_status_of_offline_device_has_no_open_line(db) -> None:
    _, link = await _pc(db, _app(running=True))
    link.online = set()
    assert "开着" not in await _Chat(db, link).send("")


@pytest.mark.parametrize("running", [True, False, None])
async def test_stop_program_sends_close(db, running) -> None:
    _, link = await _pc(db, _app(running=running))
    link.result = RunResult(job_id="x", accepted=True, message="已关闭")
    chat = _Chat(db, link)
    text = await chat.send("stop Limbus", message_id="c")
    assert text == "台式机 Limbus 已关闭"
    ((binding, message),) = link.runs
    assert (message.program, message.action, message.params) == ("process", "close", {})
    assert message.binding_id == binding.id
    assert await chat.send("stop Limbus", message_id="c") == ""
    assert len(link.runs) == 1
    assert link.stops == []
    assert await _job_count(db) == 0


@pytest.mark.parametrize("word", ["demo", "示例任务"])
async def test_stop_program_prefers_own_job(db, word) -> None:
    _, link = await _pc(db, PROGRAM, _app(running=True))
    chat = _Chat(db, link)
    await chat.send("run demo", message_id="first")
    link.runs.clear()
    assert await chat.send(f"stop {word}", message_id="s") == (
        "已让 台式机 停止 示例任务"
    )
    assert len(link.stops) == 1
    # 同一条消息重复到达：任务结束后也不能变成关闭程序
    assert await chat.send(f"stop {word}", message_id="s") == ""
    assert len(link.stops) == 1
    assert link.runs == []


async def test_stop_program_without_close(db) -> None:
    _, link = await _pc(db, _app(running=True, close=False), AALC)
    chat = _Chat(db, link)
    assert await chat.send("stop process") == (
        "台式机 没有开启远程关闭 Limbus 要在电脑客户端里勾选"
    )
    assert await chat.send("stop aalc") == NO_JOB
    assert await chat.send("stop xx") == "没有 xx 这个程序"
    assert await chat.send("stop process aalc") == "一次只能关一个程序"
    assert link.runs == link.stops == []


async def test_stop_program_of_other_identity_job(db) -> None:
    device = await _device(db, "台式机", ALICE_G1, ALICE_G2)
    link = _Link(online={device.id}, programs={device.id: (AALC,)})
    chat = _Chat(db, link)
    await chat.send("run aalc", ALICE_G1, message_id="first")
    job_id = store.job_id_for(ALICE.bot_id, "first")
    await _apply(db, device, job_id, 1, JobState.RUNNING)
    assert await chat.send("stop aalc", ALICE_G2) == NOT_YOUR_JOB
    assert link.stops == []


async def test_stop_program_on_two_computers(db) -> None:
    first = await _device(db)
    second = await _device(db, "笔记本")
    link = _Link()
    chat = _Chat(db, link)
    assert (await chat.send("stop process")).count("不在线") == 2
    link.online = {first.id, second.id}
    link.programs = {first.id: (_app(),), second.id: (_app(),)}
    assert await chat.send("stop process") == (
        "你有 2 台电脑有 Limbus 台式机 笔记本 在指令后面加 @电脑名"
    )
    assert link.runs == []
    await chat.send("stop process @笔记本")
    link.programs[first.id] = (_app(running=True),)
    await chat.send("stop process")
    assert [b.device.id for b, _ in link.runs] == [second.id, first.id]


async def test_help_of_close_action(db) -> None:
    _, link = await _pc(db, _app())
    text = await _Chat(db, link).send("help process")
    assert "关闭 关掉它\n用法 /pc stop process" in text


# ── 隔离：真实连接服务 + TLS ─────────────────────────────


async def _screen(chat: _Chat, who: Identity, message_id: str, args: str = "shot"):
    return await chat.service.handle(PcRequest(who, message_id, args))


async def _shooting_pc(server, pc):
    ws = await _online(server, pc)
    session = server.link._current[pc.id]
    session.screenshot = True
    return ws


async def test_a1_each_gets_their_own_screen(db, tmp_path) -> None:
    mine = await _pc_device(db, ALICE_G1)
    theirs = await _pc_device(db, BOB_G1)
    async with _serving(db, tmp_path) as server:
        chat = _Chat(db, server.link)
        a = await _shooting_pc(server, mine)
        b = await _shooting_pc(server, theirs)
        for turn in range(20):
            images = [_image(f"alice-{turn}"), _image(f"bob-{turn}")]
            tasks = [
                asyncio.create_task(_screen(chat, ALICE_G1, f"a{turn}")),
                asyncio.create_task(_screen(chat, BOB_G1, f"b{turn}")),
            ]
            requests = [await _expect(a, Shot), await _expect(b, Shot)]
            assert requests[0].source.tail == ALICE_G1.tail
            assert requests[1].source.tail == BOB_G1.tail
            # 各两块，交错到达，每轮换次序
            order = (1, 0, 0, 1) if turn % 2 else (0, 1, 1, 0)
            sent = [0, 0]
            for side in order:
                half = len(images[side]) // 2
                part = images[side][half:] if sent[side] else images[side][:half]
                chunk = _chunk(part, sent[side], 2, requests[side].request_id)
                await (a, b)[side].send(chunk.model_dump_json())
                sent[side] += 1
            replies = await asyncio.wait_for(asyncio.gather(*tasks), TIMEOUT)
            assert [reply.image for reply in replies] == images
        await a.close()
        await b.close()


async def test_a2_same_name_only_touches_own_computer(db, tmp_path) -> None:
    mine = await _pc_device(db, ALICE_G1, name="台式机")
    theirs = await _pc_device(db, BOB_G1, name="台式机")
    async with _serving(db, tmp_path) as server:
        chat = _Chat(db, server.link)
        a = await _shooting_pc(server, mine)
        b = await _shooting_pc(server, theirs)
        task = asyncio.create_task(_screen(chat, ALICE_G1, "s", "shot @台式机"))
        request = await _expect(a, Shot)
        await a.send(_chunk(_image("alice"), rid=request.request_id).model_dump_json())
        assert (await asyncio.wait_for(task, TIMEOUT)).image == _image("alice")
        assert "已解绑" in await chat.send("unbind 台式机", ALICE_G1)
        await _recv(a)  # 新的绑定列表
        await _silent(b)
        assert len(await store.list_bindings(db, BOB_G1)) == 1
        # A8：解绑后立即失效，没有下发
        for args in ("", "run x", "stop", "shot"):
            assert await chat.send(args, ALICE_G1) == NOT_BOUND
        await _silent(a)
        await a.close()
        await b.close()


@pytest.mark.parametrize(
    "stranger",
    [ALICE_G2, ALICE, Identity("bot2", ALICE_G1.group_openid, ALICE_G1.openid)],
    ids=["other-group", "private", "other-bot"],
)
async def test_a4_a5_same_openid_elsewhere_is_unbound(db, tmp_path, stranger) -> None:
    pc = await _pc_device(db, ALICE_G1)
    async with _serving(db, tmp_path) as server:
        chat = _Chat(db, server.link)
        ws = await _shooting_pc(server, pc)
        for args in ("", "run x", "stop", "shot", f"unbind {pc.name}"):
            assert await chat.send(args, stranger) == NOT_BOUND
        await _silent(ws)
        assert len(await store.list_bindings(db, ALICE_G1)) == 1
        await ws.close()


async def test_a12_second_identity_is_told_to_wait(db, tmp_path) -> None:
    pc = await _pc_device(db, ALICE_G1, BOB_G1)
    async with _serving(db, tmp_path) as server:
        chat = _Chat(db, server.link)
        ws = await _shooting_pc(server, pc)
        task = asyncio.create_task(_screen(chat, ALICE_G1, "a"))
        request = await _expect(ws, Shot)
        busy = await _screen(chat, BOB_G1, "b")
        assert (busy.image, busy.text) == (None, f"{pc.name} 正在截图 稍等一下")
        await ws.send(_chunk(_image("one"), rid=request.request_id).model_dump_json())
        assert (await asyncio.wait_for(task, TIMEOUT)).image == _image("one")
        await ws.close()


async def test_unbind_during_the_binding_write(db, tmp_path, monkeypatch) -> None:
    pc = await _pc_device(db, name="台式机")
    real = store.add_binding
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(pool, device_id: int, identity: Identity):
        entered.set()
        await release.wait()
        return await real(pool, device_id, identity)

    monkeypatch.setattr(store, "add_binding", slow)
    async with _serving(db, tmp_path) as server:
        chat = _Chat(db, server.link)
        ws = await _online(server, pc)
        await ws.send(PairRequest().model_dump_json())
        code = (await _expect(ws, PairCode)).code
        await chat.send(f"bind {code}")
        pending = await _expect(ws, BindPending)
        await ws.send(
            BindConfirm(request_id=pending.request_id, accept=True).model_dump_json()
        )
        await asyncio.wait_for(entered.wait(), TIMEOUT)
        unbind = asyncio.create_task(chat.send("unbind 台式机"))
        await asyncio.sleep(0.2)
        assert not unbind.done()
        release.set()
        assert await asyncio.wait_for(unbind, TIMEOUT) == "台式机 已解绑"
        assert await store.list_bindings(db, ALICE) == []
        await ws.close()


async def test_full_flow_replies_leak_nothing(db, tmp_path) -> None:
    """F1：绑定到解绑走一遍，回复里没有完整 openid、群 openid、令牌和指纹。"""
    pc = await _pc_device(db, name="台式机")
    async with _serving(db, tmp_path) as server:
        chat = _Chat(db, server.link)
        ws = await _online(server, pc)
        await ws.send(PairRequest().model_dump_json())
        code = (await _expect(ws, PairCode)).code
        replies = [await chat.send("bind"), await chat.send(f"bind {code}", ALICE_G1)]
        pending = await _expect(ws, BindPending)
        replies.append(await chat.send("", ALICE_G1))  # 确认之前仍是未绑定
        assert replies[-1] == NOT_BOUND
        await ws.send(
            BindConfirm(request_id=pending.request_id, accept=True).model_dump_json()
        )
        assert (await _expect(ws, BindResult)).ok
        await _recv(ws)
        replies.append(await chat.send("", ALICE_G1))
        replies.append(await chat.send("help nothing", ALICE_G1))
        replies.append(await chat.send("run nothing", ALICE_G1))
        replies.append(await chat.send("stop", ALICE_G1))
        replies.append(await chat.send("shot", ALICE_G1))
        replies.append(await chat.send("unbind 台式机", ALICE_G1))
        await ws.close()
    text = "\n".join(replies)
    for secret in (
        ALICE_G1.openid,
        ALICE_G1.group_openid,
        pc.token,
        server.link._identity.fingerprint,
        "127.0.0.1",
        code,
    ):
        assert secret not in text


async def test_stop_is_checked_again_by_the_link(db, tmp_path) -> None:
    pc = await _pc_device(db, ALICE_G1, ALICE_G2)
    [other] = await store.list_bindings(db, ALICE_G2)
    await _job(db, "j1", ALICE_G1)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc, jobs=[_report("j1", 1, JobState.RUNNING)])
        assert await _Chat(db, server.link).send("stop", ALICE_G2) == NOT_YOUR_JOB
        with pytest.raises(ForeignJob):
            await server.link.stop(other, "j1")
        await _silent(ws)
        assert await _Chat(db, server.link).send("stop", ALICE_G1) == (
            f"已让 {pc.name} 停止 示例任务"
        )
        assert isinstance(await _recv(ws), Stop)
        await ws.close()


async def test_reply_has_no_angle_brackets(db) -> None:
    device = await _device(db, "<b>")
    await _job(db, "j1")
    await _apply(
        db,
        device,
        "j1",
        1,
        JobState.FAILED,
        summary="<qqbot-at-everyone />",
    )
    await store.set_notify_state(db, "j1", store.NotifyState.FAILED)
    service = PcService(db, _Link())
    reply = await service.handle(PcRequest(ALICE, "m1", ""))
    assert "\uff1cb\uff1e 离线" in reply.text
    assert "\uff1cqqbot-at-everyone /\uff1e" in reply.earlier
    assert not set("<>") & set(reply.full_text)


# ── /pc ai ────────────────────────────────────────────────

ASK = ActionInfo(name="ask", title="提问", description="", default=True, prompt=True)
AI = ProgramInfo(name="ai", title="AI 操作", ready=True, note="", actions=[ASK])
SENTENCE = '打开记事本  写 "a=b & c|d %PATH%"\n第二行 @张三 ＠李四 😀 --help =x'


async def _ai_world(db, *owners: Identity):
    device = await _device(db, "台式机", *owners)
    link = _Link(online={device.id}, programs={device.id: (PROGRAM, AI)})
    return device, link, _Chat(db, link)


async def test_ai_sends_the_sentence_unchanged(db) -> None:
    _, link, chat = await _ai_world(db)
    assert await chat.send(f"ai  {SENTENCE}  ") == "台式机 开始 AI 操作 完事叫你"
    [(_, message)] = link.runs
    assert (message.program, message.action, message.params) == ("ai", "ask", {})
    assert message.prompt == SENTENCE
    row = await db.fetchrow("SELECT * FROM pc_jobs")
    assert row["params"] == {}
    assert all("记事本" not in str(value) for value in row.values())


@pytest.mark.parametrize(
    ("args", "prompt"),
    [
        ("ai @台式机 画一个圆", "画一个圆"),
        ("AI ＠台式机\n画一个圆", "画一个圆"),
        ("ai 发给 @台式机", "发给 @台式机"),
        ("ai x" + "字" * 1999, "x" + "字" * 1999),
    ],
)
async def test_ai_only_the_first_word_names_a_computer(db, args, prompt) -> None:
    _, link, chat = await _ai_world(db)
    await chat.send(args)
    assert [message.prompt for _, message in link.runs] == [prompt]


@pytest.mark.parametrize(
    ("args", "text"),
    [
        ("ai", "要写让 AI 做什么"),
        ("ai   \n ", "要写让 AI 做什么"),
        ("ai @台式机", "要写让 AI 做什么"),
        ("ai @ 画图", "@ 后面要紧跟电脑名"),
        ("ai @别的 画图", "没有叫 别的 的电脑"),
        ("ai " + "字" * 2001, "最多 2000 字"),
        ("ai a\x00b", "发不出去的字符"),
        ("ai a\ud800b", "发不出去的字符"),
    ],
)
async def test_ai_refuses_without_truncating(db, args, text) -> None:
    _, link, chat = await _ai_world(db)
    assert text in await chat.send(args)
    assert not link.runs
    assert await _job_count(db) == 0


async def test_ai_not_enabled_or_offline(db) -> None:
    device, link, chat = await _ai_world(db)
    link.programs[device.id] = (PROGRAM,)
    assert await chat.send("ai 画图") == f"台式机 {AI_DISABLED}"
    link.online.discard(device.id)
    assert "不在线" in await chat.send("ai 画图")
    assert await _job_count(db) == 0


async def test_run_points_to_ai(db) -> None:
    _, link, chat = await _ai_world(db)
    for args in ("run ai", "run ai ask", "run ai 打开记事本"):
        assert "/pc ai" in await chat.send(args)
    assert "用法 /pc ai ＜一句话＞" in await chat.send("help ai")
    assert not link.runs


def _pending(binding: store.Binding, job_id: str, code: str = "K7M4"):
    return PendingApproval(code, "q1", job_id, binding.device.id, binding, "画图", 0, 0)


@pytest.mark.parametrize(
    ("command", "decision", "text"),
    [
        ("allow k7m4", ApprovalDecision.ALLOW, "已允许 画图 只限这次任务"),
        ("deny K7M4", ApprovalDecision.DENY, "已拒绝 画图"),
    ],
)
async def test_answer_from_the_requester(db, command, decision, text) -> None:
    _, link, chat = await _ai_world(db, ALICE_G1)
    binding = await _job(db, "j1", ALICE_G1)
    link.approvals.append(_pending(binding, "j1", command.split()[1]))
    reply = await chat.send(command, ALICE_G1, message_id="answer")
    assert reply == text
    [(target, result)] = link.answers
    assert target.id == binding.id
    assert (result.request_id, result.job_id, result.decision) == (
        "q1",
        "j1",
        decision,
    )
    assert result.source == Source(kind=ALICE_G1.kind, tail=ALICE_G1.tail)
    job = await store.get_job(db, "j1")
    assert job is not None
    assert job.reply_msg_id == "answer"
    # 同一条消息重复到达不回；再发一次已经没有可回答的
    assert await chat.send(command, ALICE_G1, message_id="answer") == ""
    assert await chat.send(command, ALICE_G1) == NO_REQUEST
    assert len(link.answers) == 1


async def test_invalid_answers_look_alike_and_change_nothing(db) -> None:
    _, link, chat = await _ai_world(db, ALICE_G1, BOB_G1, ALICE_G2)
    binding = await _job(db, "j1", ALICE_G1)
    link.approvals.append(_pending(binding, "j1"))
    for who in (BOB_G1, ALICE_G2, ALICE):
        assert await chat.send("allow K7M4", who) == NO_REQUEST
    for args in ("allow 2222", "allow", "deny"):
        assert await chat.send(args, ALICE_G1) == NO_REQUEST
    assert not link.answers
    job = await store.get_job(db, "j1")
    assert job is not None
    assert job.reply_msg_id == ""
    assert "已允许" in await chat.send("allow K7M4", ALICE_G1)


@pytest.mark.parametrize(
    ("failure", "text"),
    [
        (DeviceOffline(), "不在线"),
        (DeviceTimeout(), "没有回应"),
        (BindingRevoked(), "已经解绑"),
    ],
)
async def test_answer_that_cannot_be_sent(db, failure, text) -> None:
    _, link, chat = await _ai_world(db)
    binding = await _job(db, "j1")
    link.approvals.append(_pending(binding, "j1"))
    link.failure = failure
    assert text in await chat.send("allow K7M4")


async def test_status_shows_the_question_only_to_the_requester(db) -> None:
    device, link, chat = await _ai_world(db, ALICE_G1, BOB_G1)
    binding = await _job(db, "j1", ALICE_G1)
    await _apply(db, device, "j1", 1, JobState.RUNNING)
    link.approvals.append(_pending(binding, "j1"))
    mine = await chat.send("", ALICE_G1)
    assert "想使用「画图」 /pc allow K7M4 或 /pc deny K7M4" in mine
    theirs = await chat.send("", BOB_G1)
    assert "正在执行其他任务" in theirs
    assert "画图" not in theirs
    assert "K7M4" not in theirs


async def test_status_does_not_claim_unverified_success(db) -> None:
    device, _, chat = await _ai_world(db)
    await _job(db, "j1")
    await _apply(db, device, "j1", 1, JobState.SUCCEEDED, unverified=True)
    assert "上次 示例任务 已结束 结果未核实 用时" in await chat.send("")


async def test_ai_approval_over_the_real_link(db, tmp_path) -> None:
    pc = await _pc_device(db, ALICE_G1)
    await _bind(db, pc.device, BOB_G1)
    async with _serving(db, tmp_path) as server:
        chat = _Chat(db, server.link)
        ws = await _online(server, pc)
        server.link._current[pc.id].programs = (AI,)
        task = asyncio.create_task(chat.send(f"ai {SENTENCE}", ALICE_G1))
        run = await _expect(ws, Run)
        assert run.prompt == SENTENCE
        answer = RunResult(job_id=run.job_id, accepted=True, message="")
        await ws.send(answer.model_dump_json())
        assert "开始 AI 操作" in await asyncio.wait_for(task, TIMEOUT)
        ask = ApprovalRequest(
            request_id="q1", job_id=run.job_id, subject="画图", expires_at=1e10
        )
        await ws.send(ask.model_dump_json())
        for _ in range(500):
            if server.events.asked:
                break
            await asyncio.sleep(0.01)
        [pending] = server.events.asked
        assert await chat.send(f"allow {pending.code}", BOB_G1) == NO_REQUEST
        await _silent(ws)
        assert "已允许" in await chat.send(f"allow {pending.code}", ALICE_G1)
        result = await _expect(ws, ApprovalResult)
        assert result.decision is ApprovalDecision.ALLOW
        await ws.close()


@pytest.mark.parametrize("failure", ["error", "hang"])
async def test_answer_is_sent_even_if_it_cannot_be_recorded(
    db, monkeypatch, caplog, failure
) -> None:
    _, link, chat = await _ai_world(db)
    binding = await _job(db, "j1")
    link.approvals.append(_pending(binding, "j1"))

    async def broken(*_args: object) -> None:
        if failure == "error":
            msg = "secret-detail"
            raise asyncpg.InterfaceError(msg)
        await asyncio.sleep(30)

    monkeypatch.setattr(store, "set_reply", broken)
    monkeypatch.setattr(service_module, "REPLY_WRITE_TIMEOUT", 0.05)
    assert await asyncio.wait_for(chat.send("allow K7M4"), TIMEOUT) == (
        "已允许 画图 只限这次任务"
    )
    assert len(link.answers) == 1
    assert "secret-detail" not in caplog.text

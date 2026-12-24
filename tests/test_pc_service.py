"""``/pc`` 指令：真实 PostgreSQL + 假连接服务。"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import pytest

from qq_bot.pc import store
from qq_bot.pc.binding import BindingCodes, Owner, hash_secret
from qq_bot.pc.link import (
    SHOT_TIMEOUT_SECONDS,
    DeviceOffline,
    DeviceTimeout,
    SessionView,
    ShotBusy,
    ShotFailed,
)
from qq_bot.pc.protocol import (
    ActionInfo,
    JobReport,
    JobState,
    ProgramInfo,
    Run,
    RunResult,
    Shot,
    decode_bind_string,
)
from qq_bot.pc.service import (
    HELP_TEXT,
    NO_JOB,
    NOT_BOUND,
    PRIVATE_ONLY,
    PcReply,
    PcRequest,
    PcService,
)

ALICE = Owner("bot1", "alice-openid")
BOB = Owner("bot1", "bob-openid")
START = ActionInfo(name="start", title="开始", description="跑一遍", default=True)
PROGRAM = ProgramInfo(
    name="demo", title="示例任务", ready=True, note="", actions=[START]
)


@dataclass
class _Link:
    online: set[int] = field(default_factory=set)
    result: RunResult | None = None
    failure: Exception | None = None
    runs: list[tuple[int, Run]] = field(default_factory=list)
    stops: list[tuple[int, str]] = field(default_factory=list)
    drops: list[int] = field(default_factory=list)
    screenshot: set[int] = field(default_factory=set)
    shots: list[tuple[int, Shot]] = field(default_factory=list)

    def session(self, device_id: int) -> SessionView | None:
        if device_id not in self.online:
            return None
        return SessionView((PROGRAM,), 0.0, device_id in self.screenshot)

    async def run(self, device_id: int, message: Run) -> RunResult:
        self.runs.append((device_id, message))
        if self.failure is not None:
            raise self.failure
        return self.result or RunResult(
            job_id=message.job_id, accepted=True, message=""
        )

    async def stop(self, device_id: int, job_id: str) -> None:
        self.stops.append((device_id, job_id))
        if self.failure is not None:
            raise self.failure

    async def shot(self, device_id: int, message: Shot) -> bytes:
        self.shots.append((device_id, message))
        if self.failure is not None:
            raise self.failure
        return b"jpeg-bytes"

    async def drop(self, device_id: int, *, unbound: bool) -> None:
        assert unbound
        self.drops.append(device_id)


class _Chat:
    def __init__(self, pool, link: _Link) -> None:
        self.codes = BindingCodes()
        self.service = PcService(
            pool,
            link,
            self.codes,
            public_address="203.0.113.5:8765",
            fingerprint="f" * 64,
        )
        self._count = 0

    async def send(
        self,
        args: str,
        owner: Owner = ALICE,
        *,
        group: bool = False,
        message_id: str | None = None,
    ) -> str:
        self._count += 1
        reply = await self.service.handle(
            PcRequest(owner, group, message_id or f"m{self._count}", args)
        )
        await self.service.confirm(reply)
        return reply.full_text


async def _device(pool, name: str = "台式机", owner: Owner = ALICE) -> store.Device:
    return await store.bind_device(pool, owner, name, hash_secret("t-" + name))


async def _job_count(pool) -> int:
    return await pool.fetchval("SELECT count(*) FROM pc_jobs")


async def _report(pool, device, job_id: str, seq: int, state: JobState, **kw):
    report = JobReport(
        job_id=job_id,
        program="demo",
        action="start",
        state=state,
        seq=seq,
        started_at=0.0,
        **kw,
    )
    return await store.apply_report(pool, device.id, report)


async def test_group_is_refused_without_side_effects(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    for args in ("", "run demo", "stop", "bind", "unbind 台式机"):
        assert await chat.send(args, group=True) == PRIVATE_ONLY
    assert link.runs == []
    assert link.drops == []
    assert len(await store.list_devices(db, ALICE)) == 1


async def test_unbound_user(db) -> None:
    chat = _Chat(db, _Link())
    for args in ("", "run demo", "stop", "unbind x", "help demo"):
        assert await chat.send(args) == NOT_BOUND
    assert await chat.send("help") == HELP_TEXT
    assert await chat.send("whatever") == HELP_TEXT


async def test_bind_returns_usable_code(db) -> None:
    chat = _Chat(db, _Link())
    text = await chat.send("bind")
    assert "别人发给你的绑定串不要用" in text
    payload = decode_bind_string(text.splitlines()[-1])
    assert payload.a == "203.0.113.5:8765"
    ticket = chat.codes.consume(payload.c)
    assert ticket is not None
    assert ticket.owner == ALICE


async def test_bind_when_full(db) -> None:
    for index in range(store.MAX_DEVICES):
        await _device(db, f"pc{index}")
    chat = _Chat(db, _Link())
    lines = (await chat.send("bind")).splitlines()
    assert lines[-2] == "已绑满 5 台 只能填已有的电脑名重装 新电脑先解绑一台"
    ticket = chat.codes.consume(decode_bind_string(lines[-1]).c)
    assert ticket is not None


async def test_run_accepted_with_notice(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    assert await chat.send("run demo") == "台式机 开始 示例任务 完事叫你"
    ((target, message),) = link.runs
    assert target == device.id
    assert (message.program, message.action, message.params) == ("demo", "start", {})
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
    link.failure = DeviceTimeout()
    assert await chat.send("run demo") == "台式机 没有回应 稍后发 /pc 看结果"


async def test_offline_writes_no_job(db) -> None:
    device = await _device(db)
    link = _Link()
    chat = _Chat(db, link)
    text = await chat.send("run demo")
    assert text.startswith("台式机 不在线 最后在线 今天 ")
    assert text.endswith(" 开机联网后再发一次")
    assert await _job_count(db) == 0
    link.online.add(device.id)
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
        await store.delete_device(pool, ALICE, "台式机")
        return await create(pool, job)

    monkeypatch.setattr(store, "create_job", unbind_first)
    assert await _Chat(db, link).send("run demo") == "台式机 已经解绑"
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


async def test_other_users_device_looks_missing(db) -> None:
    await _device(db, "私人电脑", BOB)
    mine = await _device(db)
    link = _Link(online={mine.id})
    chat = _Chat(db, link)
    for command in ("run demo @{}", "stop @{}", "unbind {}", "@{}"):
        theirs = await chat.send(command.format("私人电脑"))
        missing = await chat.send(command.format("不存在的"))
        assert theirs == missing.replace("不存在的", "私人电脑")
    assert link.runs == []
    assert link.drops == []
    assert len(await store.list_devices(db, BOB)) == 1


async def test_busy_status_and_stop(db) -> None:
    device = await _device(db)
    link = _Link(online={device.id})
    chat = _Chat(db, link)
    assert await chat.send("stop") == NO_JOB
    await chat.send("run demo", message_id="first")
    job_id = store.job_id_for(ALICE.bot_id, "first")
    await _report(db, device, job_id, 1, JobState.RUNNING, detail="第一步")
    busy = await chat.send("run demo")
    assert busy.startswith("台式机 正在跑 示例任务 已经 ")
    assert busy.endswith("要停就发 /pc stop")
    assert await chat.send("") == (
        "台式机 在线\n  示例任务 跑了 不到 1 分钟\n  进度 第一步\n  可用程序 demo"
    )
    assert await chat.send("stop") == "已让 台式机 停止 示例任务"
    assert link.stops == [(device.id, job_id)]
    link.failure = DeviceTimeout()
    assert await chat.send("stop") == "台式机 没有回应 稍后发 /pc 看结果"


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
    await store.create_job(
        db,
        store.NewJob("j1", device.id, "demo", "示例任务", "start", {}, "m"),
    )
    await _report(db, device, "j1", 1, JobState.SUCCEEDED)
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
    assert await chat.send("unbind") == "要写电脑名 /pc unbind <电脑名>"
    assert await chat.send("unbind 台式机") == (
        "台式机 已解绑\n正在跑的程序不会停 但不会再回报"
    )
    assert link.drops == [device.id]
    assert await store.list_devices(db, ALICE) == []


async def test_failed_result_is_carried_once(db) -> None:
    device = await _device(db)
    await store.create_job(
        db,
        store.NewJob("j1", device.id, "demo", "示例任务", "start", {}, "m"),
    )
    await _report(db, device, "j1", 1, JobState.FAILED, summary="出错了")
    await store.set_notify_state(db, "j1", store.NotifyState.FAILED)
    chat = _Chat(db, _Link())
    assert await chat.send("help", BOB) == HELP_TEXT
    assert await chat.send("help", group=True) == PRIVATE_ONLY
    first = await chat.send("help")
    assert first == f"台式机 示例任务 没跑完\n出错了\n\n{HELP_TEXT}"
    assert await chat.send("help") == HELP_TEXT


async def test_carried_result_waits_for_successful_reply(db) -> None:
    device = await _device(db)
    await store.create_job(
        db,
        store.NewJob("j1", device.id, "demo", "示例任务", "start", {}, "m"),
    )
    await _report(db, device, "j1", 1, JobState.FAILED)
    await store.set_notify_state(db, "j1", store.NotifyState.FAILED)
    service = _Chat(db, _Link()).service
    request = PcRequest(ALICE, is_group=False, message_id="x", args="help")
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
    request = PcRequest(ALICE, is_group=False, message_id="same", args="shot")
    reply = await chat.service.handle(request)
    assert (reply.image, reply.text) == (b"jpeg-bytes", "")
    assert "jpeg" not in repr(reply)
    ((target, message),) = link.shots
    assert target == device.id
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
    assert await chat.send("shot", group=True) == PRIVATE_ONLY
    assert (await chat.send("shot")).startswith("台式机 不在线")
    assert "没有叫" in await chat.send("shot @别的")
    assert (await chat.send("shot", BOB)) == NOT_BOUND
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
        (ShotBusy(), "台式机 上一张截图还没传完 稍等一下"),
        (ShotFailed("电脑锁屏了"), "台式机 截图失败 电脑锁屏了"),
        (ShotFailed(""), "台式机 截图失败"),
    ],
)
async def test_shot_failures(db, failure, text) -> None:
    device = await _device(db)
    link = _Link(online={device.id}, screenshot={device.id}, failure=failure)
    assert await _Chat(db, link).send("shot") == text

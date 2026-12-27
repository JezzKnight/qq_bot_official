"""连接服务：本机真实 TLS 连接 + 真实 PostgreSQL。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import itertools
import logging
import random
import socket
import ssl
import stat
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, TypeVar

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from qq_bot.pc import store
from qq_bot.pc.binding import GuessLimiter, Identity, PairTicket, hash_secret
from qq_bot.pc.cert import ensure_identity
from qq_bot.pc.config import PcConfig
from qq_bot.pc.link import (
    BindingRevoked,
    BindOutcome,
    ClaimStatus,
    DeviceOffline,
    DeviceTimeout,
    ForeignJob,
    LinkLimits,
    PcLink,
    ShotBusy,
    ShotFailed,
)
from qq_bot.pc.protocol import (
    MAX_BINDINGS,
    PAIR_CODE_ALPHABET,
    Auth,
    BindConfirm,
    Bindings,
    BindPending,
    BindResult,
    ErrorMessage,
    JobAck,
    JobReport,
    JobState,
    JobUpdate,
    PairCode,
    PairRefused,
    PairRequest,
    ProgramInfo,
    Programs,
    Ready,
    Register,
    Registered,
    Run,
    RunResult,
    Shot,
    ShotData,
    ShotError,
    Source,
    Stop,
    Sync,
    Unbind,
    decode_server_string,
    parse_server_message,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from qq_bot.pc.approval import PendingApproval

ALICE = Identity("bot1", "", "alice-openid")
BOB = Identity("bot1", "", "bob-openid")
CAROL = Identity("bot1", "", "carol-openid")
ALICE_G1 = Identity("bot1", "group-one", "alice-openid")
ALICE_G2 = Identity("bot1", "group-two", "alice-openid")
BOB_G1 = Identity("bot1", "group-one", "bob-openid")
TIMEOUT = 5
# 测试里所有连接都来自 127.0.0.1
ROOMY = LinkLimits(
    pending_total=100,
    pending_per_ip=100,
    unbound_sessions=100,
    unbound_per_ip=100,
    register_per_ip=100,
    register_total=100,
)
_serial = itertools.count(1)
_M = TypeVar("_M")


def _limits(**overrides) -> LinkLimits:
    return LinkLimits(**{**ROOMY.__dict__, **overrides})


@dataclass
class _Events:
    finished: list[store.Job] = field(default_factory=list)
    settled: list[tuple[PairTicket, str, BindOutcome]] = field(default_factory=list)
    asked: list[PendingApproval] = field(default_factory=list)
    still_open: list[Callable[[], bool]] = field(default_factory=list)
    # 询问能不能发出去；给异常则抛出
    deliverable: bool | Exception = True

    async def job_finished(self, job: store.Job) -> None:
        self.finished.append(job)

    async def approval_requested(
        self, pending: PendingApproval, still_open: Callable[[], bool]
    ) -> bool:
        self.asked.append(pending)
        self.still_open.append(still_open)
        if isinstance(self.deliverable, Exception):
            raise self.deliverable
        return self.deliverable

    async def bind_settled(
        self, ticket: PairTicket, device_name: str, outcome: BindOutcome
    ) -> None:
        self.settled.append((ticket, device_name, outcome))

    @property
    def outcomes(self) -> list[BindOutcome]:
        return [outcome for _, _, outcome in self.settled]


@dataclass
class _Server:
    link: PcLink
    events: _Events
    uri: str


@asynccontextmanager
async def _serving(
    pool, tmp_path, limits: LinkLimits = ROOMY, guesses: GuessLimiter | None = None
):
    config = PcConfig(
        enabled=True,
        public_address="127.0.0.1:8765",
        listen_host="127.0.0.1",
        listen_port=0,
        data_dir=tmp_path,
    )
    events = _Events()
    identity = ensure_identity(tmp_path)
    link = PcLink(config, identity, pool, events, limits, guesses)
    await link.start()
    try:
        yield _Server(link, events, f"wss://127.0.0.1:{link.port}/pc/link")
    finally:
        await asyncio.wait_for(link.close(), 30)


def _connect(uri: str, **kwargs):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return connect(uri, ssl=context, compression=None, proxy=None, **kwargs)


async def _send(ws, message) -> None:
    await ws.send(message.model_dump_json())


async def _recv(ws):
    return parse_server_message(await asyncio.wait_for(ws.recv(), TIMEOUT))


async def _expect(ws, kind: type[_M]) -> _M:
    message = await _recv(ws)
    assert isinstance(message, kind), message
    return message


async def _ids(pool, identity: Identity) -> list[int]:
    return [b.id for b in await store.list_bindings(pool, identity)]


async def _silent(ws) -> None:
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(ws.recv(), 0.2)


async def _close_code(ws) -> int:
    """读到连接关闭，返回服务端给的关闭码。"""
    with pytest.raises(ConnectionClosed) as info:
        while True:
            await asyncio.wait_for(ws.recv(), TIMEOUT)
    assert info.value.rcvd is not None
    return info.value.rcvd.code


async def _eventually(condition) -> None:
    for _ in range(500):
        if condition():
            return
        await asyncio.sleep(0.01)
    pytest.fail("等待条件超时")


@dataclass(frozen=True)
class _Pc:
    device: store.Device
    token: str

    @property
    def id(self) -> int:
        return self.device.id

    @property
    def name(self) -> str:
        return self.device.name


async def _device(pool, *owners: Identity, name: str = "") -> _Pc:
    """登记一台电脑并绑给 ``owners``。"""
    serial = next(_serial)
    token = f"token-{serial}"
    device = await store.register_device(
        pool, name or f"pc{serial}", hash_secret(token)
    )
    assert device is not None
    for owner in owners:
        await _bind(pool, device.id, owner)
    return _Pc(device, token)


async def _bind(pool, device_id: int, identity: Identity) -> store.Binding:
    binding = await store.add_binding(pool, device_id, identity)
    assert isinstance(binding, store.Binding)
    return binding


async def _binding(pool, identity: Identity, pc: _Pc) -> store.Binding:
    [binding] = [
        b for b in await store.list_bindings(pool, identity) if b.device.id == pc.id
    ]
    return binding


def _auth(pc: _Pc, protocol: int = 2) -> Auth:
    return Auth(protocol=protocol, device_id=pc.id, token=pc.token, client_version="t")


def _register(name: str = "台式机", protocol: int = 2) -> Register:
    return Register(protocol=protocol, name=name, client_version="t")


async def _online(server: _Server, pc: _Pc, jobs=()):
    """连接、鉴权、同步，返回已在线的客户端连接。"""
    previous = server.link._current.get(pc.id)
    ws = await _connect(server.uri)
    await _send(ws, _auth(pc))
    assert isinstance(await _recv(ws), Ready)
    assert isinstance(await _recv(ws), Bindings)
    program = ProgramInfo(name=pc.name, title="程序", ready=True, note="")
    await _send(ws, Sync(programs=[program], jobs=list(jobs)))
    await _eventually(
        lambda: (
            server.link.session(pc.id) is not None
            and server.link._current[pc.id] is not previous
        )
    )
    return ws


def _source(binding: store.Binding) -> Source:
    return Source(kind=binding.identity.kind, tail=binding.identity.tail)


def _run(job_id: str, binding: store.Binding) -> Run:
    return Run(
        job_id=job_id,
        program="p",
        action="start",
        params={},
        expires_at=1e10,
        source=_source(binding),
        binding_id=binding.id,
    )


async def _job(pool, binding: store.Binding, message_id: str) -> str:
    job_id = store.job_id_for(binding.identity.bot_id, message_id)
    created = await store.create_job(
        pool,
        store.NewJob(
            job_id,
            binding.device.id,
            binding.id,
            "p",
            "程序",
            "start",
            {},
            message_id,
        ),
    )
    assert created is store.JobCreation.CREATED
    return job_id


def _report(job_id: str, seq: int, state: JobState) -> JobReport:
    return JobReport(
        job_id=job_id,
        program="p",
        action="start",
        state=state,
        seq=seq,
        started_at=0.0,
    )


async def _states(pool) -> dict[str, str]:
    return dict(await pool.fetch("SELECT id, state FROM pc_jobs"))


def _ticket(identity: Identity, message_id: str = "m1") -> PairTicket:
    return PairTicket(identity, message_id)


async def _code(ws) -> str:
    await _send(ws, PairRequest())
    return (await _expect(ws, PairCode)).code


async def _pending(server: _Server, ws, identity: Identity) -> BindPending:
    """取码、在聊天里用掉、电脑收到待确认。"""
    result = await server.link.claim(await _code(ws), _ticket(identity))
    assert result.status is ClaimStatus.PENDING
    return await _expect(ws, BindPending)


async def _accept(ws, pending: BindPending) -> Bindings:
    await _send(ws, BindConfirm(request_id=pending.request_id, accept=True))
    assert (await _expect(ws, BindResult)).ok
    return await _expect(ws, Bindings)


# ── 1. 证书 ───────────────────────────────────────────────


def test_identity_is_generated_once(tmp_path) -> None:
    first = ensure_identity(tmp_path / "pc")
    second = ensure_identity(tmp_path / "pc")

    assert second.fingerprint == first.fingerprint
    assert stat.S_IMODE(first.key_path.stat().st_mode) == 0o600
    der = ssl.PEM_cert_to_DER_cert(first.cert_path.read_text())
    assert first.fingerprint == hashlib.sha256(der).hexdigest()


def test_missing_key_is_not_silently_replaced(tmp_path) -> None:
    ensure_identity(tmp_path).key_path.unlink()

    with pytest.raises(FileNotFoundError):
        ensure_identity(tmp_path)


async def test_client_sees_pinned_certificate(db, tmp_path) -> None:
    async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
        der = ws.transport.get_extra_info("ssl_object").getpeercert(binary_form=True)

        identity = ensure_identity(tmp_path)
        assert hashlib.sha256(der).hexdigest() == identity.fingerprint


# ── 2. 登记、鉴权、sync ───────────────────────────────────


async def test_register_then_authenticate(db, tmp_path) -> None:
    async with _serving(db, tmp_path) as server:
        async with _connect(server.uri) as ws:
            await _send(ws, _register())
            registered = await _expect(ws, Registered)
            assert registered.name == "台式机"
            assert await _close_code(ws) == 1000

        pc = _Pc(store.Device(registered.device_id, "台式机", None), registered.token)
        async with _connect(server.uri) as ws:
            await _send(ws, _auth(pc))
            assert isinstance(await _recv(ws), Ready)
            assert await _recv(ws) == Bindings(bindings=[])
            assert server.link.session(pc.id) is None

            await _send(ws, Sync(programs=[], jobs=[]))
            await _eventually(lambda: server.link.session(pc.id) is not None)

        await _eventually(lambda: server.link.session(pc.id) is None)


async def test_sync_reconciles_and_reports(db, tmp_path) -> None:
    pc = await _device(db, ALICE)
    binding = await _binding(db, ALICE, pc)
    finished = await _job(db, binding, "m1")
    missing = await _job(db, binding, "m2")
    await db.execute("UPDATE pc_jobs SET created_at = now() - interval '1 minute'")

    async with _serving(db, tmp_path) as server:
        report = _report(finished, 1, JobState.SUCCEEDED)
        async with _connect(server.uri) as ws:
            await _send(ws, _auth(pc))
            assert isinstance(await _recv(ws), Ready)
            assert isinstance(await _recv(ws), Bindings)
            await _send(ws, Sync(programs=[], jobs=[report]))

            assert await _recv(ws) == JobAck(job_id=finished, seq=1)
            await _eventually(lambda: len(server.events.finished) == 2)
            states = {j.id: j.state for j in server.events.finished}
            assert states == {finished: JobState.SUCCEEDED, missing: JobState.LOST}

            # 重复补报仍然确认，但不再通知
            await _send(ws, JobUpdate(job=report))
            assert await _recv(ws) == JobAck(job_id=finished, seq=1)
            assert len(server.events.finished) == 2


# ── 3. 关闭码 ─────────────────────────────────────────────


async def test_wrong_token_is_4401(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
        await _send(
            ws, Auth(protocol=2, device_id=pc.id, token="x", client_version="t")
        )
        assert await _close_code(ws) == 4401


async def test_database_failure_is_1013(db, tmp_path, monkeypatch) -> None:
    pc = await _device(db)

    async def broken(*_args: object) -> None:
        raise OSError

    for name in ("authenticate", "device_bindings"):
        with monkeypatch.context() as patch:
            patch.setattr(store, name, broken)
            async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
                await _send(ws, _auth(pc))
                assert await _close_code(ws) == 1013


@pytest.mark.parametrize("protocol", [1, 99])
@pytest.mark.parametrize("kind", ["auth", "register"])
async def test_unsupported_protocol_is_4406(db, tmp_path, protocol, kind) -> None:
    pc = await _device(db)
    message = (
        _auth(pc, protocol=protocol) if kind == "auth" else _register(protocol=protocol)
    )
    async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
        await _send(ws, message)
        assert await _close_code(ws) == 4406


@pytest.mark.parametrize("frame", ["not json", b"{}", '{"type": "sync"}'])
async def test_bad_first_frame_is_4400(db, tmp_path, frame) -> None:
    async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
        await ws.send(frame)
        assert await _close_code(ws) == 4400


async def test_too_many_messages_is_4429(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path, _limits(messages_per_minute=3)) as server:
        ws = await _online(server, pc)  # auth + sync
        await _send(ws, Sync(programs=[], jobs=[]))
        await _send(ws, Sync(programs=[], jobs=[]))
        assert await _close_code(ws) == 4429


# ── 4. 入口限制 ───────────────────────────────────────────


async def test_other_path_and_origin_are_rejected(db, tmp_path) -> None:
    async with _serving(db, tmp_path) as server:
        with pytest.raises(InvalidStatus) as info:
            await _connect(server.uri.replace("/pc/link", "/qq/webhook"))
        assert info.value.response.status_code == 404

        with pytest.raises(InvalidStatus) as info:
            await _connect(server.uri, origin="https://example.com")
        assert info.value.response.status_code == 403


async def test_silent_connection_is_dropped(db, tmp_path) -> None:
    limits = LinkLimits(auth_timeout=0.3)
    async with _serving(db, tmp_path, limits) as server:
        async with _connect(server.uri) as ws:
            assert await _close_code(ws) == 4400


@pytest.mark.parametrize(
    "limits",
    [LinkLimits(pending_total=2), LinkLimits(pending_per_ip=2)],
)
async def test_unauthenticated_connection_limit(db, tmp_path, limits) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path, limits) as server:
        first = await _connect(server.uri)
        second = await _connect(server.uri)
        with pytest.raises(Exception):  # noqa: B017
            await _connect(server.uri, open_timeout=TIMEOUT)

        # 鉴权成功后让出名额
        await _send(first, _auth(pc))
        assert isinstance(await _recv(first), Ready)
        third = await _connect(server.uri)
        for ws in (first, second, third):
            await ws.close()


async def _refused_auth(server: _Server, pc: _Pc) -> None:
    async with _connect(server.uri) as ws:
        await _send(ws, _auth(pc))
        assert await _close_code(ws) == 4429


async def test_bound_session_limit(db, tmp_path) -> None:
    one = await _device(db, ALICE)
    two = await _device(db, BOB)
    async with _serving(db, tmp_path, _limits(sessions=1)) as server:
        ws = await _online(server, one)
        await _refused_auth(server, two)
        # 已在线设备重连不占新名额
        again = await _online(server, one)
        await ws.close()
        await again.close()


# ── 5. 下发只到目标设备 ───────────────────────────────────


async def test_run_and_stop_go_only_to_target(db, tmp_path) -> None:
    mine = await _device(db, ALICE)
    theirs = await _device(db, BOB)
    binding = await _binding(db, ALICE, mine)
    job_id = await _job(db, binding, "m1")

    async with _serving(db, tmp_path) as server:
        a = await _online(server, mine)
        b = await _online(server, theirs)

        pending = asyncio.create_task(server.link.run(binding, _run(job_id, binding)))
        assert await _recv(a) == _run(job_id, binding)
        # 别的设备伪造应答无效
        await _send(b, RunResult(job_id=job_id, accepted=False, message="假"))
        await _send(a, RunResult(job_id=job_id, accepted=True, message="好"))
        result = await asyncio.wait_for(pending, TIMEOUT)

        assert (result.accepted, result.message) == (True, "好")
        await _silent(b)
        assert await _states(db) == {job_id: "pending"}

        await server.link.stop(binding, job_id)
        assert await _recv(a) == Stop(job_id=job_id, source=_source(binding))
        await a.close()
        await b.close()


async def test_rejected_run_is_recorded(db, tmp_path) -> None:
    pc = await _device(db, ALICE)
    binding = await _binding(db, ALICE, pc)
    job_id = await _job(db, binding, "m1")
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = asyncio.create_task(server.link.run(binding, _run(job_id, binding)))
        await _recv(ws)
        await _send(ws, RunResult(job_id=job_id, accepted=False, message="锁屏"))

        assert not (await asyncio.wait_for(pending, TIMEOUT)).accepted
        # run() 返回时已经落库
        [job] = await store.latest_jobs(db, ALICE)
        assert (job.state, job.summary) == (JobState.REJECTED, "锁屏")
        await ws.close()


# ── 6. 替换连接 ───────────────────────────────────────────


async def test_new_connection_replaces_old(db, tmp_path) -> None:
    pc = await _device(db, ALICE)
    async with _serving(db, tmp_path) as server:
        old = await _online(server, pc)
        new = await _online(server, pc)

        assert await _close_code(old) == 4409
        with pytest.raises(ConnectionClosed):
            await _send(old, Sync(programs=[], jobs=[]))
        await asyncio.sleep(0.2)  # 等旧连接的断开事件走完
        view = server.link.session(pc.id)
        assert view is not None
        assert [p.name for p in view.programs] == [pc.name]
        await new.close()


async def test_dead_connection_does_not_replace_live_one(
    db, tmp_path, monkeypatch
) -> None:
    pc = await _device(db, ALICE)
    binding = await _binding(db, ALICE, pc)
    async with _serving(db, tmp_path) as server:
        live = await _online(server, pc)
        real = store.authenticate
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow(pool, device_id: int, token_hash: str):
            entered.set()
            await release.wait()
            return await real(pool, device_id, token_hash)

        monkeypatch.setattr(store, "authenticate", slow)
        gone = await _connect(server.uri)
        await _send(gone, _auth(pc))
        await asyncio.wait_for(entered.wait(), TIMEOUT)
        await gone.close()
        release.set()
        await asyncio.sleep(0.2)

        job_id = await _job(db, binding, "live")
        await server.link.stop(binding, job_id)
        assert await _recv(live) == Stop(job_id=job_id, source=_source(binding))
        await live.close()


async def test_superseded_session_leaves_close_code_to_replacer(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        session = server.link._current.pop(pc.id)

        await _send(ws, Sync(programs=[], jobs=[]))
        await _silent(ws)

        await session.ws.close(4409)
        assert await _close_code(ws) == 4409


async def test_recheck_closes_only_unstarted_older_jobs(db, tmp_path) -> None:
    pc = await _device(db, ALICE)
    binding = await _binding(db, ALICE, pc)
    # 刚创建就断线重连：对账的宽限会放过它
    unsent = await _job(db, binding, "m1")
    started = await _job(db, binding, "m2")
    async with _serving(db, tmp_path, _limits(recheck_delay=2.0)) as server:
        ws = await _online(server, pc)
        assert server.events.finished == []
        later = await _job(db, binding, "m3")
        await _send(ws, JobUpdate(job=_report(started, 1, JobState.RUNNING)))

        await _eventually(lambda: len(server.events.finished) == 1)
        assert server.events.finished[0].id == unsent
        states = await _states(db)
        assert states == {unsent: "lost", started: "running", later: "pending"}
        await ws.close()


# ── 7. 等待者 ─────────────────────────────────────────────


async def test_run_times_out(db, tmp_path) -> None:
    pc = await _device(db, ALICE)
    binding = await _binding(db, ALICE, pc)
    async with _serving(db, tmp_path, _limits(run_timeout=0.3)) as server:
        ws = await _online(server, pc)
        with pytest.raises(DeviceTimeout):
            await server.link.run(binding, _run("x", binding))
        assert server.link._current[pc.id].waiters == {}
        await ws.close()


async def test_disconnect_releases_waiter(db, tmp_path) -> None:
    pc = await _device(db, ALICE)
    binding = await _binding(db, ALICE, pc)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = asyncio.create_task(server.link.run(binding, _run("x", binding)))
        await _recv(ws)
        await ws.close()

        # 远短于 run_timeout
        with pytest.raises(DeviceTimeout):
            await asyncio.wait_for(pending, 2)


async def test_offline_device(db, tmp_path) -> None:
    pc = await _device(db, ALICE)
    binding = await _binding(db, ALICE, pc)
    async with _serving(db, tmp_path) as server:
        with pytest.raises(DeviceOffline):
            await server.link.run(binding, _run("x", binding))
        with pytest.raises(DeviceOffline):
            await server.link.stop(binding, "x")
        with pytest.raises(DeviceOffline):
            await server.link.shot(binding, _shot(binding))


# ── 8、9. 异常隔离与日志 ──────────────────────────────────


async def test_failure_in_one_connection_keeps_server_alive(
    db, tmp_path, monkeypatch
) -> None:
    broken_pc = await _device(db, ALICE)
    other = await _device(db, BOB)
    real = store.apply_report

    async def flaky(pool, device_id: int, report: JobReport):
        if device_id == broken_pc.id:
            raise RuntimeError("boom")
        return await real(pool, device_id, report)

    monkeypatch.setattr(store, "apply_report", flaky)
    async with _serving(db, tmp_path) as server:
        healthy = await _online(server, other)
        ws = await _online(server, broken_pc)
        await _send(ws, JobUpdate(job=_report("x", 1, JobState.RUNNING)))

        assert await _close_code(ws) == 1013
        assert server.link.session(other.id) is not None
        again = await _online(server, broken_pc)
        await again.close()
        await healthy.close()


async def test_logs_contain_no_secrets(db, tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    async with _serving(db, tmp_path) as server:
        async with _connect(server.uri) as ws:
            await _send(ws, _register())
            registered = await _expect(ws, Registered)
        pc = _Pc(store.Device(registered.device_id, "台式机", None), registered.token)
        ws = await _online(server, pc)
        code = await _code(ws)
        await server.link.claim(code, _ticket(ALICE))
        await _accept(ws, await _expect(ws, BindPending))
        await ws.send('{"type": "sync", "programs": "' + pc.token + '"}')
        assert await _close_code(ws) == 4400

    # 测试自己的客户端在 DEBUG 下会打印帧，只看服务端的记录
    text = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name != "websockets.client"
    )
    assert "新增绑定" in text
    assert pc.token not in text
    assert code not in text
    assert ALICE.openid not in text
    # 服务器串写进启动日志
    [line] = [r.getMessage() for r in caplog.records if "服务器串" in r.getMessage()]
    assert decode_server_string(line.split()[-1]).a == "127.0.0.1:8765"


# ── 验收 ──────────────────────────────────────────────────


async def test_fifty_clients_and_clean_close(db, tmp_path) -> None:
    devices = [
        await _device(db, Identity("bot1", "", f"user{index // 5}"))
        for index in range(50)
    ]
    before = asyncio.all_tasks()
    async with _serving(db, tmp_path) as server:
        port = server.link.port
        clients = await asyncio.gather(*(_online(server, d) for d in devices))
        assert all(server.link.session(d.id) is not None for d in devices)
    for ws in clients:
        assert await _close_code(ws) == 1001
        await ws.close()

    await _eventually(lambda: asyncio.all_tasks() <= before)
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))


# ── 截图 ──────────────────────────────────────────────────

JPEG = b"\xff\xd8\xff" + b"x" * 100


def _shot(binding: store.Binding, request_id: str = "r1") -> Shot:
    return Shot(request_id=request_id, expires_at=1e10, source=_source(binding))


def _chunk(data: bytes, index: int = 0, total: int = 1, rid: str = "r1") -> ShotData:
    encoded = base64.b64encode(data).decode()
    return ShotData(request_id=rid, index=index, total=total, data=encoded)


async def _shooting(
    server: _Server, binding: store.Binding, ws, request_id: str = "r1"
) -> asyncio.Task[bytes]:
    """发起截图并等客户端收到请求。"""
    message = _shot(binding, request_id)
    task = asyncio.create_task(server.link.shot(binding, message))
    assert await _recv(ws) == message
    return task


async def _owned(db) -> tuple[_Pc, store.Binding]:
    pc = await _device(db, ALICE)
    return pc, await _binding(db, ALICE, pc)


async def test_screenshot_flag_follows_client(db, tmp_path) -> None:
    device = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, device)

        def enabled() -> bool:
            view = server.link.session(device.id)
            return view is not None and view.screenshot

        assert not enabled()
        await _send(ws, Programs(programs=[], screenshot=True))
        await _eventually(enabled)
        await _send(ws, Sync(programs=[], jobs=[]))
        await _eventually(lambda: not enabled())
        await ws.close()


async def test_chunks_are_assembled_and_not_rate_limited(db, tmp_path) -> None:
    device, binding = await _owned(db)
    image = JPEG + bytes(range(256)) * 4000
    parts = [image[i : i + 32768] for i in range(0, len(image), 32768)]
    assert len(parts) > 3
    limits = _limits(messages_per_minute=3)
    async with _serving(db, tmp_path, limits) as server:
        ws = await _online(server, device)  # auth + sync 用掉 2 条
        task = await _shooting(server, binding, ws)
        with pytest.raises(ShotBusy):
            await server.link.shot(binding, _shot(binding, "r2"))
        for index, part in enumerate(parts):
            await _send(ws, _chunk(part, index, len(parts)))
        assert await asyncio.wait_for(task, TIMEOUT) == image
        # 请求结束后的块计数：第 3 条放过，第 4 条超限
        await _send(ws, _chunk(JPEG))
        await _send(ws, _chunk(JPEG))
        assert await _close_code(ws) == 4429


async def test_chunks_for_another_request_are_counted(db, tmp_path) -> None:
    device, binding = await _owned(db)
    limits = _limits(messages_per_minute=3)
    async with _serving(db, tmp_path, limits) as server:
        ws = await _online(server, device)
        task = await _shooting(server, binding, ws)
        await _send(ws, _chunk(JPEG, rid="other"))
        await _send(ws, _chunk(JPEG, rid="other"))
        assert await _close_code(ws) == 4429
        with pytest.raises(DeviceTimeout):
            await asyncio.wait_for(task, TIMEOUT)


@pytest.mark.parametrize(
    "chunks",
    [
        [_chunk(JPEG, index=1, total=2)],
        [_chunk(JPEG, total=0)],
        [_chunk(JPEG, total=33)],
        [_chunk(JPEG, 0, 3), _chunk(JPEG, 1, 2)],
        [_chunk(JPEG, 0, 3), _chunk(JPEG, 0, 3)],
        [_chunk(JPEG + b"x" * 32768)],
        [_chunk(b"")],
        [ShotData(request_id="r1", index=0, total=1, data="不是 base64")],
        [_chunk(b"\x89PNG")],
    ],
)
async def test_invalid_screenshot_fails_without_disconnect(
    db, tmp_path, chunks
) -> None:
    device, binding = await _owned(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, device)
        task = await _shooting(server, binding, ws)
        for chunk in chunks:
            await _send(ws, chunk)
        with pytest.raises(ShotFailed):
            await asyncio.wait_for(task, TIMEOUT)
        # 连接还在，可以再来一次
        task = await _shooting(server, binding, ws)
        await _send(ws, _chunk(JPEG))
        assert await asyncio.wait_for(task, TIMEOUT) == JPEG
        await ws.close()


async def test_shot_error_reaches_the_waiter(db, tmp_path) -> None:
    device, binding = await _owned(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, device)
        task = await _shooting(server, binding, ws)
        await _send(ws, ShotError(request_id="other", message="不相干"))
        await _send(ws, ShotError(request_id="r1", message="电脑锁屏了"))
        with pytest.raises(ShotFailed) as info:
            await asyncio.wait_for(task, TIMEOUT)
        assert info.value.message == "电脑锁屏了"
        await ws.close()


@pytest.mark.parametrize("how", ["timeout", "disconnect", "close", "cancel"])
async def test_waiter_is_released(db, tmp_path, how) -> None:
    device, binding = await _owned(db)
    limits = _limits(shot_timeout=0.3 if how == "timeout" else TIMEOUT * 4)
    async with _serving(db, tmp_path, limits) as server:
        with pytest.raises(DeviceOffline):
            await server.link.shot(binding, _shot(binding))
        ws = await _online(server, device)
        task = await _shooting(server, binding, ws)
        await _send(ws, _chunk(JPEG, 0, 2))
        session = server.link._current[device.id]
        pending = session.shot
        assert pending is not None
        await _eventually(lambda: pending._next == 1)
        if how == "disconnect":
            await ws.close()
        elif how == "close":
            await server.link.close()
        elif how == "cancel":
            task.cancel()
        expected = asyncio.CancelledError if how == "cancel" else DeviceTimeout
        with pytest.raises(expected):
            await asyncio.wait_for(task, TIMEOUT)
        assert session.shot is None
        assert not pending._buffer
        await ws.close()


# ── A. 隔离 ───────────────────────────────────────────────


def _image(label: str) -> bytes:
    return b"\xff\xd8\xff" + label.encode() * 40


async def _request(ws) -> Shot:
    return await _expect(ws, Shot)


async def test_a1_interleaved_screenshots_do_not_mix(db, tmp_path) -> None:
    mine = await _device(db, ALICE_G1)
    theirs = await _device(db, BOB_G1)
    a_binding = await _binding(db, ALICE_G1, mine)
    b_binding = await _binding(db, BOB_G1, theirs)
    shuffle = random.Random(18).shuffle

    async with _serving(db, tmp_path) as server:
        a = await _online(server, mine)
        b = await _online(server, theirs)
        for turn in range(20):
            images = [_image(f"alice-{turn}"), _image(f"bob-{turn}")]
            rids = [f"a{turn}", f"b{turn}"]
            tasks = [
                asyncio.create_task(server.link.shot(binding, _shot(binding, rid)))
                for binding, rid in zip((a_binding, b_binding), rids, strict=True)
            ]
            assert (await _request(a)).request_id == rids[0]
            assert (await _request(b)).request_id == rids[1]
            # 两边各两块，打乱交错次序（同一边内部保持顺序）
            order = [0, 0, 1, 1]
            shuffle(order)
            sent = [0, 0]
            for side in order:
                half = len(images[side]) // 2
                part = images[side][:half] if sent[side] == 0 else images[side][half:]
                await _send((a, b)[side], _chunk(part, sent[side], 2, rids[side]))
                sent[side] += 1
            assert await asyncio.wait_for(asyncio.gather(*tasks), TIMEOUT) == images
        await a.close()
        await b.close()


async def test_a6_removal_while_waiting_for_screenshot(db, tmp_path) -> None:
    pc = await _device(db, ALICE, BOB)
    alice = await _binding(db, ALICE, pc)
    bob = await _binding(db, BOB, pc)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        task = await _shooting(server, alice, ws)
        await _send(ws, _chunk(_image("old"), 0, 2))
        await _send(ws, Unbind(binding_id=alice.id))
        with pytest.raises(BindingRevoked):
            await asyncio.wait_for(task, TIMEOUT)
        assert isinstance(await _recv(ws), Bindings)

        # 迟到的块不影响下一次请求
        task = await _shooting(server, bob, ws, "r2")
        await _send(ws, _chunk(_image("old"), 1, 2))
        await _send(ws, _chunk(_image("new"), rid="r2"))
        assert await asyncio.wait_for(task, TIMEOUT) == _image("new")
        await ws.close()


async def test_a7_removal_after_image_completed(db, tmp_path) -> None:
    pc, binding = await _owned(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        task = await _shooting(server, binding, ws)
        session = server.link._current[pc.id]
        pending = session.shot
        assert pending is not None
        # 中间没有 await：图收完了，等待者还没恢复
        assert pending.take(_chunk(_image("x")))
        assert pending.waiter.done()
        server.link._revoke(pc.id, binding.id)
        with pytest.raises(BindingRevoked):
            await asyncio.wait_for(task, TIMEOUT)
        await ws.close()


@pytest.mark.parametrize("entry", ["chat", "device"])
async def test_a9_removed_binding_sends_nothing(db, tmp_path, entry) -> None:
    pc, binding = await _owned(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        job_id = await _job(db, binding, "m1")
        if entry == "chat":
            assert await server.link.unbind(binding)
        else:
            await _send(ws, Unbind(binding_id=binding.id))
        assert await _recv(ws) == Bindings(bindings=[])

        with pytest.raises(BindingRevoked):
            await server.link.run(binding, _run(job_id, binding))
        with pytest.raises(BindingRevoked):
            await server.link.stop(binding, job_id)
        with pytest.raises(BindingRevoked):
            await server.link.shot(binding, _shot(binding))
        await _silent(ws)
        assert await _states(db) == {}
        await ws.close()

    # 离线时解除的也一样
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        with pytest.raises(BindingRevoked):
            await server.link.stop(binding, "x")
        await ws.close()


async def test_a9_binding_of_another_device_is_refused(db, tmp_path) -> None:
    mine, binding = await _owned(db)
    theirs = await _device(db, BOB)
    forged = store.Binding(binding.id, theirs.device, ALICE, binding.bound_at)
    async with _serving(db, tmp_path) as server:
        a = await _online(server, mine)
        b = await _online(server, theirs)
        with pytest.raises(BindingRevoked):
            await server.link.shot(forged, _shot(forged))
        await _silent(b)
        await a.close()
        await b.close()


async def test_a10_other_device_cannot_answer(db, tmp_path) -> None:
    mine, binding = await _owned(db)
    theirs = await _device(db, BOB)
    job_id = await _job(db, binding, "m1")
    async with _serving(db, tmp_path) as server:
        a = await _online(server, mine)
        b = await _online(server, theirs)
        shot = await _shooting(server, binding, a)
        run = asyncio.create_task(server.link.run(binding, _run(job_id, binding)))
        assert isinstance(await _recv(a), Run)

        await _send(b, _chunk(_image("bob")))
        await _send(b, ShotError(request_id="r1", message="假"))
        await _send(b, RunResult(job_id=job_id, accepted=False, message="假"))
        await _send(b, JobUpdate(job=_report(job_id, 1, JobState.FAILED)))
        # 终态确认说明 b 的消息都处理过了
        assert await _recv(b) == JobAck(job_id=job_id, seq=1)
        assert not shot.done()
        assert not run.done()
        assert await _states(db) == {job_id: "pending"}
        assert server.events.finished == []

        await _send(a, _chunk(_image("alice")))
        await _send(a, RunResult(job_id=job_id, accepted=True, message="好"))
        assert await asyncio.wait_for(shot, TIMEOUT) == _image("alice")
        assert (await asyncio.wait_for(run, TIMEOUT)).accepted
        await a.close()
        await b.close()


async def test_a11_other_device_cannot_unbind_or_confirm(db, tmp_path) -> None:
    mine, binding = await _owned(db)
    theirs = await _device(db, BOB)
    async with _serving(db, tmp_path) as server:
        a = await _online(server, mine)
        b = await _online(server, theirs)
        pending = await _pending(server, a, CAROL)

        await _send(b, BindConfirm(request_id=pending.request_id, accept=True))
        await _silent(b)
        await _send(b, Unbind(binding_id=binding.id))
        answer = await _expect(b, Bindings)
        assert [i.tail for i in answer.bindings] == [BOB.tail]
        # 与不存在的编号回应相同
        await _send(b, Unbind(binding_id=10**9))
        assert await _recv(b) == answer
        assert await store.list_bindings(db, CAROL) == []
        assert await _ids(db, ALICE) == [binding.id]

        await _accept(a, pending)
        await a.close()
        await b.close()


async def test_a12_two_identities_cannot_share_a_screenshot(db, tmp_path) -> None:
    pc = await _device(db, ALICE, BOB)
    alice = await _binding(db, ALICE, pc)
    bob = await _binding(db, BOB, pc)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        task = await _shooting(server, alice, ws)
        with pytest.raises(ShotBusy):
            await server.link.shot(bob, _shot(bob, "r2"))
        await _send(ws, _chunk(_image("a")))
        assert await asyncio.wait_for(task, TIMEOUT) == _image("a")
        await ws.close()


async def test_a15_late_chunks_after_reconnect_are_dropped(db, tmp_path) -> None:
    pc, binding = await _owned(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        task = await _shooting(server, binding, ws)
        await _send(ws, _chunk(_image("old"), 0, 2))
        await ws.close()
        with pytest.raises(DeviceTimeout):
            await asyncio.wait_for(task, TIMEOUT)

        ws = await _online(server, pc)
        task = await _shooting(server, binding, ws, "r2")
        await _send(ws, _chunk(_image("old"), 1, 2))
        await _send(ws, _chunk(_image("new"), rid="r2"))
        assert await asyncio.wait_for(task, TIMEOUT) == _image("new")
        await ws.close()


async def test_a16_removal_during_first_load(db, tmp_path, monkeypatch) -> None:
    pc, binding = await _owned(db)
    real = store.device_bindings
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(pool, device_id: int):
        rows = await real(pool, device_id)
        entered.set()
        await release.wait()
        return rows

    monkeypatch.setattr(store, "device_bindings", slow)
    async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
        await _send(ws, _auth(pc))
        await asyncio.wait_for(entered.wait(), TIMEOUT)
        removal = asyncio.create_task(server.link.unbind(binding))
        await asyncio.sleep(0.1)
        assert not removal.done()
        release.set()
        assert await asyncio.wait_for(removal, TIMEOUT)

        assert isinstance(await _recv(ws), Ready)
        assert len((await _expect(ws, Bindings)).bindings) == 1
        assert await _recv(ws) == Bindings(bindings=[])
        assert server.link._current[pc.id].bindings == {}


# ── B. 绑定 ───────────────────────────────────────────────


@pytest.mark.parametrize("identity", [ALICE, ALICE_G1], ids=["private", "group"])
async def test_b1_full_flow(db, tmp_path, identity) -> None:
    async with _serving(db, tmp_path) as server:
        async with _connect(server.uri) as ws:
            await _send(ws, _register())
            registered = await _expect(ws, Registered)
        pc = _Pc(store.Device(registered.device_id, "台式机", None), registered.token)
        ws = await _online(server, pc)
        code = await _code(ws)
        assert len(code) == 8
        assert set(code) <= set(PAIR_CODE_ALPHABET)

        ticket = _ticket(identity)
        result = await server.link.claim(code, ticket)
        assert (result.status, result.device_name) == (ClaimStatus.PENDING, "台式机")
        pending = await _expect(ws, BindPending)
        assert (pending.kind, pending.tail, pending.group_tail) == (
            identity.kind,
            identity.tail,
            identity.group_tail,
        )
        # B2：确认之前什么都没有
        assert await store.list_bindings(db, identity) == []
        assert server.link._current[pc.id].bindings == {}
        assert server.events.settled == []

        [info] = (await _accept(ws, pending)).bindings
        [binding] = await store.list_bindings(db, identity)
        assert (info.binding_id, info.tail) == (binding.id, identity.tail)
        await _eventually(lambda: server.events.outcomes == [BindOutcome.BOUND])
        assert server.events.settled[0][:2] == (ticket, "台式机")

        job_id = await _job(db, binding, "b1")
        await server.link.stop(binding, job_id)
        assert await _recv(ws) == Stop(job_id=job_id, source=_source(binding))
        await ws.close()


async def test_b3_decline(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _pending(server, ws, ALICE)
        await _send(ws, BindConfirm(request_id=pending.request_id, accept=False))
        result = await _expect(ws, BindResult)
        assert (result.ok, result.request_id) == (False, pending.request_id)
        await _eventually(lambda: server.events.outcomes == [BindOutcome.DECLINED])
        assert await store.list_bindings(db, ALICE) == []
        await ws.close()


async def test_b3_confirm_times_out(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path, _limits(confirm_ttl=0.3)) as server:
        ws = await _online(server, pc)
        pending = await _pending(server, ws, ALICE)
        result = await _expect(ws, BindResult)
        assert (result.ok, result.request_id) == (False, pending.request_id)
        await _send(ws, BindConfirm(request_id=pending.request_id, accept=True))
        await _silent(ws)
        assert server.events.outcomes == [BindOutcome.EXPIRED]
        assert await store.list_bindings(db, ALICE) == []
        await ws.close()


async def test_b3_new_code_voids_pending(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _pending(server, ws, ALICE)
        await _send(ws, PairRequest())
        result = await _expect(ws, BindResult)
        assert (result.ok, result.request_id) == (False, pending.request_id)
        assert isinstance(await _recv(ws), PairCode)
        await _send(ws, BindConfirm(request_id=pending.request_id, accept=True))
        await _silent(ws)
        assert server.events.outcomes == [BindOutcome.EXPIRED]
        assert await store.list_bindings(db, ALICE) == []
        await ws.close()


@pytest.mark.parametrize("how", ["disconnect", "replaced"])
async def test_b3_lost_connection_voids_code_and_pending(db, tmp_path, how) -> None:
    first = await _device(db)
    second = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, first)
        other = await _online(server, second)
        await _pending(server, ws, ALICE)
        code = await _code(other)
        sockets = [ws, other]
        if how == "disconnect":
            await ws.close()
            await other.close()
            await _eventually(lambda: not server.link._current)
        else:
            sockets += [
                await _online(server, first),
                await _online(server, second),
            ]
        await _eventually(lambda: server.events.outcomes == [BindOutcome.EXPIRED])
        result = await server.link.claim(code, _ticket(BOB))
        assert result.status is ClaimStatus.BAD_CODE
        assert await store.list_bindings(db, ALICE) == []
        assert len(server.events.settled) == 1
        for socket_ in sockets:
            await socket_.close()


async def test_b4_used_expired_and_unknown_codes_look_alike(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path, _limits(pair_code_ttl=0.5)) as server:
        ws = await _online(server, pc)
        used = await _code(ws)
        assert (await server.link.claim(used, _ticket(ALICE))).status is (
            ClaimStatus.PENDING
        )
        await _recv(ws)
        again = await server.link.claim(used, _ticket(BOB))

        await _send(ws, PairRequest())
        await _expect(ws, BindResult)  # 上一个待确认随重新取码作废
        expired = (await _expect(ws, PairCode)).code
        await asyncio.sleep(0.6)
        late = await server.link.claim(expired, _ticket(BOB))
        unknown = await server.link.claim("AAAAAAAA", _ticket(BOB))

        assert again == late == unknown
        assert (again.status, again.device_name) == (ClaimStatus.BAD_CODE, "")
        await ws.close()


async def test_b4_one_code_two_claimers(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        code = await _code(ws)
        results = await asyncio.gather(
            server.link.claim(code, _ticket(ALICE)),
            server.link.claim(code, _ticket(BOB)),
        )
        assert sorted(r.status.value for r in results) == ["bad_code", "pending"]
        assert isinstance(await _recv(ws), BindPending)
        await _silent(ws)
        await ws.close()


async def test_b5_old_codes_are_void(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        old = await _code(ws)
        current = await _code(ws)
        assert (await server.link.claim(old, _ticket(ALICE))).status is (
            ClaimStatus.BAD_CODE
        )
        await ws.close()
    async with _serving(db, tmp_path) as server:  # 重启
        ws = await _online(server, pc)
        result = await server.link.claim(current, _ticket(ALICE))
        assert result.status is ClaimStatus.BAD_CODE
        await ws.close()


async def test_b6_guessing_is_locked_per_identity(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        code = await _code(ws)
        for _ in range(5):
            result = await server.link.claim("AAAAAAAA", _ticket(ALICE))
            assert result.status is ClaimStatus.BAD_CODE
        blocked = await server.link.claim(code, _ticket(ALICE))
        assert blocked.status is ClaimStatus.TOO_MANY
        # 码没有被消费，别的身份不受影响
        assert (await server.link.claim(code, _ticket(BOB))).status is (
            ClaimStatus.PENDING
        )
        await ws.close()


async def test_b6_lock_expires(db, tmp_path) -> None:
    now = [datetime(2026, 12, 26, tzinfo=timezone.utc)]
    pc = await _device(db)
    guesses = GuessLimiter(lambda: now[0])
    async with _serving(db, tmp_path, guesses=guesses) as server:
        ws = await _online(server, pc)
        for _ in range(5):
            await server.link.claim("AAAAAAAA", _ticket(ALICE))
        now[0] += timedelta(minutes=11)
        result = await server.link.claim(await _code(ws), _ticket(ALICE))
        assert result.status is ClaimStatus.PENDING
        await ws.close()


async def test_b7_stray_confirms_have_no_effect(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        await _send(ws, BindConfirm(request_id="none", accept=True))
        pending = await _pending(server, ws, ALICE)
        await _send(ws, BindConfirm(request_id="wrong", accept=True))
        await _silent(ws)
        await _accept(ws, pending)
        await _send(ws, BindConfirm(request_id=pending.request_id, accept=True))
        await _silent(ws)
        assert len(await store.list_bindings(db, ALICE)) == 1
        assert server.events.outcomes == [BindOutcome.BOUND]
        assert server.link.session(pc.id) is not None
        await ws.close()


async def test_b8_declined_stranger_then_owner(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        stolen = await _pending(server, ws, BOB_G1)
        assert stolen.tail == BOB_G1.tail
        await _send(ws, BindConfirm(request_id=stolen.request_id, accept=False))
        await _recv(ws)
        await _accept(ws, await _pending(server, ws, ALICE_G1))
        assert await store.list_bindings(db, BOB_G1) == []
        await ws.close()


async def test_b9_many_identities_on_one_computer(db, tmp_path) -> None:
    pc = await _device(db)
    owners = [ALICE, ALICE_G1, ALICE_G2, BOB_G1]
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        listings = [
            await _accept(ws, await _pending(server, ws, owner)) for owner in owners
        ]
        assert len(listings[-1].bindings) == len(owners)
        bindings = [await _binding(db, owner, pc) for owner in owners]

        assert await server.link.unbind(bindings[1])
        assert len((await _expect(ws, Bindings)).bindings) == 3
        for index, binding in enumerate(bindings):
            if index == 1:
                with pytest.raises(BindingRevoked):
                    await server.link.stop(binding, "x")
            else:
                job_id = await _job(db, binding, f"b9-{index}")
                await server.link.stop(binding, job_id)
                assert await _recv(ws) == Stop(job_id=job_id, source=_source(binding))
        await ws.close()


@pytest.mark.parametrize(
    ("status", "names"),
    [
        (ClaimStatus.SAME_NAME, ["台式机"]),
        (ClaimStatus.DEVICE_LIMIT, [f"other{i}" for i in range(store.MAX_DEVICES)]),
    ],
)
async def test_b10_conditions_checked_at_claim_and_confirm(
    db, tmp_path, status, names
) -> None:
    pc = await _device(db, name="台式机")
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _pending(server, ws, ALICE)
        # 待确认期间在别处绑满或出现同名
        for name in names:
            await _device(db, ALICE, name=name)
        await _send(ws, BindConfirm(request_id=pending.request_id, accept=True))
        result = await _expect(ws, BindResult)
        assert not result.ok
        await _eventually(lambda: server.events.outcomes == [BindOutcome.REFUSED])
        assert server.link._current[pc.id].bindings == {}

        # 收到码时就能发现的直接回原因，不进入待确认
        claim = await server.link.claim(await _code(ws), _ticket(ALICE))
        assert (claim.status, claim.device_name) == (status, "台式机")
        refused = await _expect(ws, PairRefused)
        assert refused.message.startswith("配对码已用掉 ")
        assert refused.retry_after == 0
        await _silent(ws)
        assert len(server.events.settled) == 1
        await ws.close()


async def test_b10_already_bound_and_deleted_device(db, tmp_path) -> None:
    pc = await _device(db, ALICE)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        claim = await server.link.claim(await _code(ws), _ticket(ALICE))
        assert claim.status is ClaimStatus.ALREADY_BOUND
        refused = await _expect(ws, PairRefused)
        assert (refused.message, refused.retry_after) == (
            "配对码已用掉 已经绑过了",
            0,
        )

        pending = await _pending(server, ws, BOB)
        await db.execute("DELETE FROM pc_devices")
        await _send(ws, BindConfirm(request_id=pending.request_id, accept=True))
        assert not (await _expect(ws, BindResult)).ok
        await _eventually(lambda: server.events.outcomes == [BindOutcome.REFUSED])
        await ws.close()


async def test_b11_code_spelling(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        code = await _code(ws)
        typed = f" {code[:4].lower()}-{code[4:6]} {code[6:]} "
        result = await server.link.claim(typed, _ticket(ALICE))
        assert result.status is ClaimStatus.PENDING
        await ws.close()


async def test_incomplete_identity_is_refused_without_queries(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        code = await _code(ws)
        for ticket in (
            _ticket(Identity("", "", "a")),
            _ticket(Identity("bot1", "g", "")),
            _ticket(ALICE, ""),
        ):
            result = await server.link.claim(code, ticket)
            assert result.status is ClaimStatus.BAD_CODE
        assert server.link._current[pc.id].code_hash is not None
        await ws.close()


async def test_pairing_before_sync_is_ignored(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
        await _send(ws, _auth(pc))
        await _recv(ws)
        await _recv(ws)
        await _send(ws, PairRequest())
        await _silent(ws)


# ── C. 限制与清理 ─────────────────────────────────────────


async def _registers(server: _Server, name: str) -> bool:
    async with _connect(server.uri) as ws:
        await _send(ws, _register(name))
        message = await _recv(ws)
        if isinstance(message, Registered):
            return True
        assert isinstance(message, ErrorMessage)
        assert message.code == "register_limited"
        assert await _close_code(ws) == 4429
        return False


@pytest.mark.parametrize("cap", ["per_ip", "total", "library"])
async def test_c1_registration_limits(db, tmp_path, monkeypatch, cap) -> None:
    limits = ROOMY
    if cap == "per_ip":
        limits = _limits(register_per_ip=2)
    elif cap == "total":
        limits = _limits(register_total=2)
    else:
        monkeypatch.setattr(store, "MAX_UNBOUND_DEVICES", 2)
    bound = await _device(db, ALICE)
    async with _serving(db, tmp_path, limits) as server:
        assert await _registers(server, "a")
        assert await _registers(server, "b")
        assert not await _registers(server, "c")
        ws = await _online(server, bound)
        await ws.close()


@pytest.mark.parametrize("field_name", ["unbound_sessions", "unbound_per_ip"])
async def test_c2_unbound_sessions_do_not_squeeze_bound(
    db, tmp_path, field_name
) -> None:
    idle = await _device(db)
    extra = await _device(db)
    bound = await _device(db, ALICE)
    async with _serving(db, tmp_path, _limits(**{field_name: 1})) as server:
        first = await _online(server, idle)
        await _refused_auth(server, extra)
        other = await _online(server, bound)

        # 绑定后让出未绑定名额；移除后重新占用（已在线的不断开）
        await _accept(first, await _pending(server, first, BOB))
        second = await _online(server, extra)
        binding = await _binding(db, BOB, idle)
        assert await server.link.unbind(binding)
        assert server.link.session(idle.id) is not None
        for ws in (first, second, other):
            await ws.close()


async def test_c3_pair_request_rate(db, tmp_path) -> None:
    pc = await _device(db)
    async with _serving(db, tmp_path, _limits(pair_requests=2)) as server:
        ws = await _online(server, pc)
        await _code(ws)
        kept = await _code(ws)
        await _send(ws, PairRequest())
        refused = await _expect(ws, PairRefused)
        assert 0 < refused.retry_after <= 600
        # 连接不断，已有的码还能用
        result = await server.link.claim(kept, _ticket(ALICE))
        assert result.status is ClaimStatus.PENDING
        await ws.close()


async def test_c3_full_bindings_get_no_code(db, tmp_path) -> None:
    owners = [Identity("bot1", "", f"u{i}") for i in range(MAX_BINDINGS)]
    pc = await _device(db, *owners)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        await _send(ws, PairRequest())
        assert isinstance(await _recv(ws), PairRefused)
        await ws.close()


async def test_c4_purge_at_start_and_before_register(db, tmp_path) -> None:
    stale = await _device(db)
    bound = await _device(db, ALICE)
    fresh = await _device(db)

    async def age() -> None:
        await db.execute(
            "UPDATE pc_devices SET last_seen_at = now() - interval '8 days' "
            "WHERE id <> $1",
            fresh.id,
        )

    async def ids() -> set[int]:
        return {r["id"] for r in await db.fetch("SELECT id FROM pc_devices")}

    await age()
    async with _serving(db, tmp_path) as server:
        assert await ids() == {bound.id, fresh.id}
        assert stale.id not in await ids()

        online = await _device(db)
        ws = await _online(server, online)
        later = await _device(db)
        await age()
        assert await _registers(server, "new")
        remaining = await ids()
        assert online.id in remaining  # 在线的不删
        assert later.id not in remaining
        await ws.close()


# ── G. 解绑 ───────────────────────────────────────────────


async def test_g1_only_the_current_identity_is_removed(db, tmp_path) -> None:
    pc = await _device(db, ALICE, ALICE_G1, ALICE_G2)
    target = await _binding(db, ALICE_G1, pc)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        assert await server.link.unbind(target)
        assert [i.group_tail for i in (await _expect(ws, Bindings)).bindings] == [
            None,
            ALICE_G2.group_tail,
        ]
        for index, owner in enumerate((ALICE, ALICE_G2)):
            binding = await _binding(db, owner, pc)
            await server.link.stop(binding, await _job(db, binding, f"g1-{index}"))
            assert isinstance(await _recv(ws), Stop)
        # 重复解绑没有副作用
        assert not await server.link.unbind(target)
        await _silent(ws)
        await ws.close()


@pytest.mark.parametrize("entry", ["chat", "device"])
async def test_g6_removal_while_waiting_for_run_result(db, tmp_path, entry) -> None:
    pc, binding = await _owned(db)
    job_id = await _job(db, binding, "m1")
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        run = asyncio.create_task(server.link.run(binding, _run(job_id, binding)))
        await _recv(ws)
        if entry == "chat":
            assert await server.link.unbind(binding)
        else:
            await _send(ws, Unbind(binding_id=binding.id))
        with pytest.raises(BindingRevoked):
            await asyncio.wait_for(run, 2)
        assert await _recv(ws) == Bindings(bindings=[])
        assert server.link._current[pc.id].waiters == {}

        # 迟到的应答和终态上报：没有通知，仍然确认
        await _send(ws, RunResult(job_id=job_id, accepted=False, message="晚"))
        await _send(ws, JobUpdate(job=_report(job_id, 1, JobState.SUCCEEDED)))
        assert await _recv(ws) == JobAck(job_id=job_id, seq=1)
        assert server.events.finished == []
        await ws.close()


async def test_a14_other_identity_job_cannot_be_stopped(db, tmp_path) -> None:
    pc = await _device(db, ALICE_G1, ALICE_G2)
    mine = await _binding(db, ALICE_G1, pc)
    other = await _binding(db, ALICE_G2, pc)
    job_id = await _job(db, mine, "m1")
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc, jobs=[_report(job_id, 1, JobState.RUNNING)])
        for target in (job_id, "no-such-job"):
            with pytest.raises(ForeignJob):
                await server.link.stop(other, target)
        await _silent(ws)
        await server.link.stop(mine, job_id)
        assert await _recv(ws) == Stop(job_id=job_id, source=_source(mine))
        await ws.close()


async def test_busy_rejection_does_not_store_client_text(db, tmp_path) -> None:
    pc, binding = await _owned(db)
    job_id = await _job(db, binding, "m1")
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = asyncio.create_task(server.link.run(binding, _run(job_id, binding)))
        await _recv(ws)
        await _send(
            ws,
            RunResult(
                job_id=job_id, accepted=False, code="busy", message="别人的任务名"
            ),
        )
        await asyncio.wait_for(pending, TIMEOUT)
        job = await store.get_job(db, job_id)
        assert job is not None
        assert job.summary == "正在执行其他任务"
        await ws.close()


async def test_g9_cancel_pending(db, tmp_path) -> None:
    pc = await _device(db, name="Desk")
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _pending(server, ws, ALICE)
        assert not await server.link.cancel_pending(BOB, "desk")
        assert not await server.link.cancel_pending(ALICE, "other")
        assert await server.link.cancel_pending(ALICE, "desk")
        result = await _expect(ws, BindResult)
        assert (result.ok, result.request_id) == (False, pending.request_id)
        await _send(ws, BindConfirm(request_id=pending.request_id, accept=True))
        await _silent(ws)
        assert server.events.settled == []
        assert await store.list_bindings(db, ALICE) == []
        await ws.close()


async def test_g10_confirm_first_then_cancel(db, tmp_path, monkeypatch) -> None:
    pc = await _device(db, name="desk")
    real = store.add_binding
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(pool, device_id: int, identity: Identity):
        entered.set()
        await release.wait()
        return await real(pool, device_id, identity)

    monkeypatch.setattr(store, "add_binding", slow)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _pending(server, ws, ALICE)
        await _send(ws, BindConfirm(request_id=pending.request_id, accept=True))
        await asyncio.wait_for(entered.wait(), TIMEOUT)
        cancel = asyncio.create_task(server.link.cancel_pending(ALICE, "desk"))
        await asyncio.sleep(0.1)
        assert not cancel.done()
        release.set()
        assert not await asyncio.wait_for(cancel, TIMEOUT)
        assert (await _expect(ws, BindResult)).ok
        assert len(await store.list_bindings(db, ALICE)) == 1
        await ws.close()


async def test_session_replaced_while_writing_binding(
    db, tmp_path, monkeypatch
) -> None:
    pc = await _device(db)
    real = store.add_binding
    entered, release = asyncio.Event(), asyncio.Event()

    async def slow(pool, device_id: int, identity: Identity):
        entered.set()
        await release.wait()
        return await real(pool, device_id, identity)

    monkeypatch.setattr(store, "add_binding", slow)
    async with _serving(db, tmp_path) as server:
        old = await _online(server, pc)
        pending = await _pending(server, old, ALICE)
        await _send(old, BindConfirm(request_id=pending.request_id, accept=True))
        await asyncio.wait_for(entered.wait(), TIMEOUT)
        new = await _connect(server.uri)
        await _send(new, _auth(pc))
        await asyncio.sleep(0.1)
        release.set()
        assert isinstance(await _recv(new), Ready)
        assert len((await _expect(new, Bindings)).bindings) == 1
        await _eventually(lambda: server.events.outcomes == [BindOutcome.BOUND])
        await new.close()


async def test_g11_offline_unbind(db, tmp_path) -> None:
    pc, binding = await _owned(db)
    async with _serving(db, tmp_path) as server:
        assert await server.link.unbind(binding)
        async with _connect(server.uri) as ws:
            await _send(ws, _auth(pc))
            await _recv(ws)
            assert await _recv(ws) == Bindings(bindings=[])


async def test_g12_remove_last_then_pair_again(db, tmp_path) -> None:
    pc, binding = await _owned(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        for _ in range(2):  # 重复移除只会再收到一次当前列表
            await _send(ws, Unbind(binding_id=binding.id))
            assert await _recv(ws) == Bindings(bindings=[])
        listing = await _accept(ws, await _pending(server, ws, ALICE))
        assert listing.bindings[0].binding_id != binding.id
        await ws.close()


@pytest.mark.parametrize("entry", ["chat", "device"])
async def test_g13_delete_failure_keeps_binding(
    db, tmp_path, monkeypatch, entry
) -> None:
    pc, binding = await _owned(db)

    async def broken(*_args: object) -> bool:
        raise OSError

    monkeypatch.setattr(store, "delete_binding", broken)
    monkeypatch.setattr(store, "delete_device_binding", broken)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        if entry == "chat":
            with pytest.raises(OSError):
                await server.link.unbind(binding)
            await server.link.stop(binding, await _job(db, binding, "g13"))
            assert isinstance(await _recv(ws), Stop)
        else:
            await _send(ws, Unbind(binding_id=binding.id))
            assert await _close_code(ws) == 1013
        assert await _ids(db, ALICE) == [binding.id]
        await ws.close()


# ── 写库结果不明、写库中取消、重连频率 ────────────────────


def _after_commit(monkeypatch, name: str, then) -> None:
    """``store.<name>`` 照常提交，然后执行 ``then``（抛错或挂住）。"""
    real = getattr(store, name)

    async def wrapped(*args):
        await real(*args)
        await then()

    monkeypatch.setattr(store, name, wrapped)


async def _lost_reply() -> None:
    raise asyncio.TimeoutError


async def _hang() -> None:
    await asyncio.sleep(60)


async def test_unbind_committed_but_timed_out_is_cleaned_up(
    db, tmp_path, monkeypatch
) -> None:
    pc, binding = await _owned(db)
    _after_commit(monkeypatch, "delete_binding", _lost_reply)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        with pytest.raises(asyncio.TimeoutError):
            await server.link.unbind(binding)
        assert await _recv(ws) == Bindings(bindings=[])
        with pytest.raises(BindingRevoked):
            await server.link.stop(binding, "x")
        await ws.close()


async def test_unbind_of_missing_row_clears_memory(db, tmp_path) -> None:
    pc, binding = await _owned(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        assert await store.delete_binding(db, binding.id, ALICE)
        assert not await server.link.unbind(binding)
        assert await _recv(ws) == Bindings(bindings=[])
        with pytest.raises(BindingRevoked):
            await server.link.stop(binding, "x")
        await ws.close()


async def test_device_removal_committed_but_timed_out_is_revoked(
    db, tmp_path, monkeypatch
) -> None:
    pc, binding = await _owned(db)
    _after_commit(monkeypatch, "delete_device_binding", _hang)
    async with _serving(db, tmp_path, _limits(handle_timeout=0.5)) as server:
        ws = await _online(server, pc)
        await _send(ws, Unbind(binding_id=binding.id))
        assert await _close_code(ws) == 1013
        await _eventually(lambda: binding.id in server.link._revoked)


async def test_other_device_removal_does_not_revoke(db, tmp_path) -> None:
    pc, binding = await _owned(db)
    other = await _device(db, BOB)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        intruder = await _online(server, other)
        await _send(intruder, Unbind(binding_id=binding.id))
        assert len((await _expect(intruder, Bindings)).bindings) == 1
        await server.link.stop(binding, await _job(db, binding, "keep"))
        assert isinstance(await _recv(ws), Stop)
        await ws.close()
        await intruder.close()


@pytest.mark.parametrize("committed", [True, False])
async def test_binding_write_timeout_reports_what_the_database_says(
    db, tmp_path, monkeypatch, committed
) -> None:
    pc = await _device(db)
    if committed:
        _after_commit(monkeypatch, "add_binding", _hang)
    else:

        async def stuck(*_args: object) -> None:
            await _hang()

        monkeypatch.setattr(store, "add_binding", stuck)
    async with _serving(db, tmp_path, _limits(handle_timeout=0.5)) as server:
        ws = await _online(server, pc)
        pending = await _pending(server, ws, ALICE)
        await _send(ws, BindConfirm(request_id=pending.request_id, accept=True))
        assert await _close_code(ws) == 1013
        expected = BindOutcome.BOUND if committed else BindOutcome.REFUSED
        await _eventually(lambda: server.events.outcomes == [expected])
        assert len(await _ids(db, ALICE)) == int(committed)


@pytest.mark.parametrize("committed", [True, False])
async def test_cancel_waits_until_uncertain_write_is_checked(
    db, tmp_path, monkeypatch, committed
) -> None:
    """写库超时、连接已经没了，但还没查清有没有提交。"""
    pc = await _device(db, name="desk")
    real_add, real_load = store.add_binding, store.device_bindings
    checking, release = asyncio.Event(), asyncio.Event()

    async def stuck(*args):
        if committed:
            await real_add(*args)
        await _hang()

    async def slow_load(*args):
        checking.set()
        await release.wait()
        return await real_load(*args)

    monkeypatch.setattr(store, "add_binding", stuck)
    async with _serving(db, tmp_path, _limits(handle_timeout=2)) as server:
        ws = await _online(server, pc)
        pending = await _pending(server, ws, ALICE)
        monkeypatch.setattr(store, "device_bindings", slow_load)
        await _send(ws, BindConfirm(request_id=pending.request_id, accept=True))
        assert await _close_code(ws) == 1013
        await _eventually(lambda: pc.id not in server.link._current)
        await asyncio.wait_for(checking.wait(), TIMEOUT)
        cancel = asyncio.create_task(server.link.cancel_pending(ALICE, "DESK"))
        await asyncio.sleep(0.1)
        assert not cancel.done()
        release.set()
        assert not await asyncio.wait_for(cancel, TIMEOUT)
        assert len(await _ids(db, ALICE)) == int(committed)
        assert server.link._writing == {}


async def test_reconnects_are_limited_per_device(db, tmp_path) -> None:
    pc = await _device(db)
    other = await _device(db)
    async with _serving(db, tmp_path) as server:
        # 令牌不对的不占这台设备的次数
        async with _connect(server.uri) as ws:
            await _send(ws, _auth(_Pc(pc.device, "wrong")))
            assert await _close_code(ws) == 4401
        opened = [await _online(server, pc) for _ in range(10)]
        async with _connect(server.uri) as ws:
            await _send(ws, _auth(pc))
            assert await _close_code(ws) == 4429
        # 超限的连接不能顶掉当前会话
        assert server.link.session(pc.id) is not None
        opened.append(await _online(server, other))
        for ws in opened:
            await ws.close()

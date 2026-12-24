"""连接服务：本机真实 TLS 连接 + 真实 PostgreSQL。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import socket
import ssl
import stat
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from qq_bot.pc import store
from qq_bot.pc.binding import BindingCodes, Owner, hash_secret
from qq_bot.pc.cert import ensure_identity
from qq_bot.pc.config import PcConfig
from qq_bot.pc.link import (
    DeviceOffline,
    DeviceTimeout,
    LinkLimits,
    PcLink,
    ShotBusy,
    ShotFailed,
)
from qq_bot.pc.protocol import (
    Auth,
    Bind,
    Bound,
    ErrorMessage,
    JobAck,
    JobReport,
    JobState,
    JobUpdate,
    ProgramInfo,
    Programs,
    Ready,
    Run,
    RunResult,
    Shot,
    ShotData,
    ShotError,
    Stop,
    Sync,
    Unbound,
    parse_server_message,
)

ALICE = Owner("bot1", "alice-openid")
BOB = Owner("bot1", "bob-openid")
TIMEOUT = 5
# 测试里所有连接都来自 127.0.0.1
ROOMY = LinkLimits(pending_total=100, pending_per_ip=100)


@dataclass
class _Events:
    finished: list[store.Job] = field(default_factory=list)
    bound: list[store.Device] = field(default_factory=list)

    async def job_finished(self, job: store.Job) -> None:
        self.finished.append(job)

    async def device_bound(self, device, ticket) -> None:  # noqa: ARG002
        self.bound.append(device)


@dataclass
class _Server:
    link: PcLink
    codes: BindingCodes
    events: _Events
    uri: str


@asynccontextmanager
async def _serving(pool, tmp_path, limits: LinkLimits = ROOMY):
    config = PcConfig(
        enabled=True,
        public_address="127.0.0.1:0",
        listen_host="127.0.0.1",
        listen_port=0,
        data_dir=tmp_path,
    )
    codes, events = BindingCodes(), _Events()
    link = PcLink(config, ensure_identity(tmp_path), pool, codes, events, limits)
    await link.start()
    try:
        yield _Server(link, codes, events, f"wss://127.0.0.1:{link.port}/pc/link")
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


async def _device(pool, owner: Owner = ALICE, name: str = "台式机") -> store.Device:
    return await store.bind_device(pool, owner, name, hash_secret("token-" + name))


def _auth(device: store.Device, protocol: int = 1) -> Auth:
    return Auth(
        protocol=protocol,
        device_id=device.id,
        token="token-" + device.name,
        client_version="t",
    )


async def _online(server: _Server, device: store.Device, jobs=()):
    """连接、鉴权、同步，返回已在线的客户端连接。"""
    ws = await _connect(server.uri)
    await _send(ws, _auth(device))
    assert isinstance(await _recv(ws), Ready)
    program = ProgramInfo(name=device.name, title="程序", ready=True, note="")
    await _send(ws, Sync(programs=[program], jobs=list(jobs)))
    await _eventually(lambda: server.link.session(device.id) is not None)
    return ws


def _run(job_id: str) -> Run:
    return Run(job_id=job_id, program="p", action="start", params={}, expires_at=1e10)


async def _job(pool, device: store.Device, message_id: str) -> str:
    job_id = store.job_id_for(device.owner.bot_id, message_id)
    await store.create_job(
        pool,
        store.NewJob(job_id, device.id, "p", "程序", "start", {}, message_id),
    )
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


# ── 2. 绑定、鉴权、sync ───────────────────────────────────


async def test_bind_then_authenticate(db, tmp_path) -> None:
    async with _serving(db, tmp_path) as server:
        code = server.codes.issue(ALICE, "m1")
        async with _connect(server.uri) as ws:
            await _send(
                ws, Bind(protocol=1, code=code, name="台式机", client_version="t")
            )
            bound = await _recv(ws)
            assert isinstance(bound, Bound)
            assert bound.owner_hint == ALICE.user_openid[-6:]
            assert await _close_code(ws) == 1000
        await _eventually(lambda: len(server.events.bound) == 1)

        async with _connect(server.uri) as ws:
            await _send(
                ws,
                Auth(
                    protocol=1,
                    device_id=bound.device_id,
                    token=bound.token,
                    client_version="t",
                ),
            )
            assert isinstance(await _recv(ws), Ready)
            assert server.link.session(bound.device_id) is None

            await _send(ws, Sync(programs=[], jobs=[]))
            await _eventually(lambda: server.link.session(bound.device_id) is not None)

        await _eventually(lambda: server.link.session(bound.device_id) is None)


async def test_bind_code_is_single_use(db, tmp_path) -> None:
    async with _serving(db, tmp_path) as server:
        code = server.codes.issue(ALICE, "m1")
        message = Bind(protocol=1, code=code, name="台式机", client_version="t")
        async with _connect(server.uri) as ws:
            await _send(ws, message)
            assert isinstance(await _recv(ws), Bound)
        async with _connect(server.uri) as ws:
            await _send(ws, message)
            assert isinstance(await _recv(ws), ErrorMessage)
            assert await _close_code(ws) == 4401


async def test_sync_reconciles_and_reports(db, tmp_path) -> None:
    device = await _device(db)
    finished = await _job(db, device, "m1")
    missing = await _job(db, device, "m2")
    await db.execute("UPDATE pc_jobs SET created_at = now() - interval '1 minute'")

    async with _serving(db, tmp_path) as server:
        report = _report(finished, 1, JobState.SUCCEEDED)
        async with _connect(server.uri) as ws:
            await _send(ws, _auth(device))
            assert isinstance(await _recv(ws), Ready)
            await _send(ws, Sync(programs=[], jobs=[report]))

            assert await _recv(ws) == JobAck(job_id=finished, seq=1)
            await _eventually(lambda: len(server.events.finished) == 2)
            states = {j.id: j.state for j in server.events.finished}
            assert states == {finished: JobState.SUCCEEDED, missing: JobState.LOST}

            # 重复补报仍然确认，但不再通知
            await _send(ws, JobUpdate(job=report))
            assert await _recv(ws) == JobAck(job_id=finished, seq=1)
            assert len(server.events.finished) == 2


async def test_foreign_job_is_acked_but_untouched(db, tmp_path) -> None:
    mine = await _device(db)
    theirs = await _device(db, BOB, "笔记本")
    job_id = await _job(db, mine, "m1")

    async with _serving(db, tmp_path) as server:
        ws = await _online(server, theirs)
        await _send(ws, JobUpdate(job=_report(job_id, 1, JobState.FAILED)))

        assert await _recv(ws) == JobAck(job_id=job_id, seq=1)
        [job] = await store.latest_jobs(db, ALICE)
        assert job.state is JobState.PENDING
        assert server.events.finished == []
        await ws.close()


# ── 3. 关闭码 ─────────────────────────────────────────────


async def test_wrong_token_is_4401(db, tmp_path) -> None:
    device = await _device(db)
    async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
        await _send(
            ws,
            Auth(protocol=1, device_id=device.id, token="x", client_version="t"),
        )
        assert await _close_code(ws) == 4401


async def test_database_failure_is_1013(db, tmp_path, monkeypatch) -> None:
    device = await _device(db)

    async def broken(*_args: object) -> None:
        raise OSError

    monkeypatch.setattr(store, "authenticate", broken)
    async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
        await _send(ws, _auth(device))
        assert await _close_code(ws) == 1013


async def test_unsupported_protocol_is_4406(db, tmp_path) -> None:
    device = await _device(db)
    async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
        await _send(ws, _auth(device, protocol=99))
        assert await _close_code(ws) == 4406


@pytest.mark.parametrize("frame", ["not json", b"{}", '{"type": "sync"}'])
async def test_bad_first_frame_is_4400(db, tmp_path, frame) -> None:
    async with _serving(db, tmp_path) as server, _connect(server.uri) as ws:
        await ws.send(frame)
        assert await _close_code(ws) == 4400


async def test_too_many_messages_is_4429(db, tmp_path) -> None:
    device = await _device(db)
    limits = LinkLimits(messages_per_minute=3)
    async with _serving(db, tmp_path, limits) as server:
        ws = await _online(server, device)  # auth + sync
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
    device = await _device(db)
    async with _serving(db, tmp_path, limits) as server:
        first = await _connect(server.uri)
        second = await _connect(server.uri)
        with pytest.raises(Exception):  # noqa: B017
            await _connect(server.uri, open_timeout=TIMEOUT)

        # 鉴权成功后让出名额
        await _send(first, _auth(device))
        assert isinstance(await _recv(first), Ready)
        third = await _connect(server.uri)
        for ws in (first, second, third):
            await ws.close()


async def test_session_limit(db, tmp_path) -> None:
    one = await _device(db)
    two = await _device(db, BOB, "笔记本")
    async with _serving(db, tmp_path, LinkLimits(sessions=1)) as server:
        ws = await _online(server, one)
        async with _connect(server.uri) as extra:
            await _send(extra, _auth(two))
            assert await _close_code(extra) == 4429
        # 已在线设备重连不占新名额
        again = await _online(server, one)
        await ws.close()
        await again.close()


# ── 5. 下发只到目标设备 ───────────────────────────────────


async def test_run_goes_only_to_target(db, tmp_path) -> None:
    mine = await _device(db)
    theirs = await _device(db, BOB, "笔记本")
    job_id = await _job(db, mine, "m1")

    async with _serving(db, tmp_path) as server:
        a = await _online(server, mine)
        b = await _online(server, theirs)

        pending = asyncio.create_task(server.link.run(mine.id, _run(job_id)))
        assert await _recv(a) == _run(job_id)
        # 别的设备伪造应答无效
        await _send(b, RunResult(job_id=job_id, accepted=False, message="假"))
        await _send(a, RunResult(job_id=job_id, accepted=True, message="好"))
        result = await asyncio.wait_for(pending, TIMEOUT)

        assert (result.accepted, result.message) == (True, "好")
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(b.recv(), 0.2)
        [job] = await store.latest_jobs(db, ALICE)
        assert job.state is JobState.PENDING

        await server.link.stop(mine.id, job_id)
        assert await _recv(a) == Stop(job_id=job_id)
        await a.close()
        await b.close()


async def test_rejected_run_is_recorded(db, tmp_path) -> None:
    device = await _device(db)
    job_id = await _job(db, device, "m1")
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, device)
        pending = asyncio.create_task(server.link.run(device.id, _run(job_id)))
        await _recv(ws)
        await _send(ws, RunResult(job_id=job_id, accepted=False, message="锁屏"))

        assert not (await asyncio.wait_for(pending, TIMEOUT)).accepted
        # run() 返回时已经落库
        [job] = await store.latest_jobs(db, ALICE)
        assert (job.state, job.summary) == (JobState.REJECTED, "锁屏")
        await ws.close()


# ── 6. 替换连接、解绑 ─────────────────────────────────────


async def test_new_connection_replaces_old(db, tmp_path) -> None:
    device = await _device(db)
    async with _serving(db, tmp_path) as server:
        old = await _online(server, device)
        new = await _online(server, device)

        assert await _close_code(old) == 4409
        with pytest.raises(ConnectionClosed):
            await _send(old, Sync(programs=[], jobs=[]))
        await asyncio.sleep(0.2)  # 等旧连接的断开事件走完
        view = server.link.session(device.id)
        assert view is not None
        assert [p.name for p in view.programs] == ["台式机"]
        await new.close()


async def test_drop_sends_unbound(db, tmp_path) -> None:
    device = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, device)
        await server.link.drop(device.id, unbound=True)

        assert isinstance(await _recv(ws), Unbound)
        assert await _close_code(ws) == 1000
        assert server.link.session(device.id) is None
        with pytest.raises(DeviceOffline):
            await server.link.run(device.id, _run("x"))


async def test_dead_connection_does_not_replace_live_one(
    db, tmp_path, monkeypatch
) -> None:
    device = await _device(db)
    async with _serving(db, tmp_path) as server:
        live = await _online(server, device)
        real = store.authenticate
        entered, release = asyncio.Event(), asyncio.Event()

        async def slow(pool, device_id: int, token_hash: str):
            entered.set()
            await release.wait()
            return await real(pool, device_id, token_hash)

        monkeypatch.setattr(store, "authenticate", slow)
        gone = await _connect(server.uri)
        await _send(gone, _auth(device))
        await asyncio.wait_for(entered.wait(), TIMEOUT)
        await gone.close()
        release.set()
        await asyncio.sleep(0.2)

        await server.link.stop(device.id, "x")
        assert await _recv(live) == Stop(job_id="x")
        await live.close()


async def test_superseded_session_leaves_close_code_to_replacer(db, tmp_path) -> None:
    device = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, device)
        session = server.link._current.pop(device.id)

        await _send(ws, Sync(programs=[], jobs=[]))
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(ws.recv(), 0.3)

        await session.ws.close(4409)
        assert await _close_code(ws) == 4409


async def test_recheck_closes_only_unstarted_older_jobs(db, tmp_path) -> None:
    device = await _device(db)
    # 刚创建就断线重连：对账的宽限会放过它
    unsent = await _job(db, device, "m1")
    started = await _job(db, device, "m2")
    async with _serving(db, tmp_path, LinkLimits(recheck_delay=0.5)) as server:
        ws = await _online(server, device)
        assert server.events.finished == []
        later = await _job(db, device, "m3")
        await _send(ws, JobUpdate(job=_report(started, 1, JobState.RUNNING)))

        await _eventually(lambda: len(server.events.finished) == 1)
        assert server.events.finished[0].id == unsent
        states = dict(await db.fetch("SELECT id, state FROM pc_jobs"))
        assert states == {unsent: "lost", started: "running", later: "pending"}
        await ws.close()


# ── 7. 等待者 ─────────────────────────────────────────────


async def test_run_times_out(db, tmp_path) -> None:
    device = await _device(db)
    async with _serving(db, tmp_path, LinkLimits(run_timeout=0.3)) as server:
        ws = await _online(server, device)
        with pytest.raises(DeviceTimeout):
            await server.link.run(device.id, _run("x"))
        assert server.link._current[device.id].waiters == {}
        await ws.close()


async def test_disconnect_releases_waiter(db, tmp_path) -> None:
    device = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, device)
        pending = asyncio.create_task(server.link.run(device.id, _run("x")))
        await _recv(ws)
        await ws.close()

        # 远短于 run_timeout
        with pytest.raises(DeviceTimeout):
            await asyncio.wait_for(pending, 2)


async def test_offline_device(db, tmp_path) -> None:
    async with _serving(db, tmp_path) as server:
        with pytest.raises(DeviceOffline):
            await server.link.run(1, _run("x"))
        with pytest.raises(DeviceOffline):
            await server.link.stop(1, "x")


# ── 8、9. 异常隔离与日志 ──────────────────────────────────


async def test_failure_in_one_connection_keeps_server_alive(
    db, tmp_path, monkeypatch
) -> None:
    broken_device = await _device(db)
    other = await _device(db, BOB, "笔记本")
    real = store.apply_report

    async def flaky(pool, device_id: int, report: JobReport):
        if device_id == broken_device.id:
            raise RuntimeError("boom")
        return await real(pool, device_id, report)

    monkeypatch.setattr(store, "apply_report", flaky)
    async with _serving(db, tmp_path) as server:
        healthy = await _online(server, other)
        ws = await _online(server, broken_device)
        await _send(ws, JobUpdate(job=_report("x", 1, JobState.RUNNING)))

        assert await _close_code(ws) == 1013
        assert server.link.session(other.id) is not None
        again = await _online(server, broken_device)
        await again.close()
        await healthy.close()


async def test_logs_contain_no_secrets(db, tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    async with _serving(db, tmp_path) as server:
        code = server.codes.issue(ALICE, "m1")
        async with _connect(server.uri) as ws:
            await _send(
                ws, Bind(protocol=1, code=code, name="台式机", client_version="t")
            )
            bound = await _recv(ws)
            assert isinstance(bound, Bound)
        async with _connect(server.uri) as ws:
            auth = Auth(
                protocol=1,
                device_id=bound.device_id,
                token=bound.token,
                client_version="t",
            )
            await _send(ws, auth)
            await _recv(ws)
            await ws.send('{"type": "sync", "programs": "' + bound.token + '"}')
            assert await _close_code(ws) == 4400

    # 测试自己的客户端在 DEBUG 下会打印帧，只看服务端的记录
    text = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name != "websockets.client"
    )
    assert "绑定成功" in text
    assert bound.token not in text
    assert code not in text


# ── 验收 ──────────────────────────────────────────────────


async def test_fifty_clients_and_clean_close(db, tmp_path) -> None:
    devices = [
        await _device(db, Owner("bot1", f"user{index // 5}"), f"pc{index}")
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


def _shot(request_id: str = "r1") -> Shot:
    return Shot(request_id=request_id, expires_at=1e10)


def _chunk(data: bytes, index: int = 0, total: int = 1, rid: str = "r1") -> ShotData:
    encoded = base64.b64encode(data).decode()
    return ShotData(request_id=rid, index=index, total=total, data=encoded)


async def _shooting(server: _Server, device, ws) -> asyncio.Task[bytes]:
    """发起截图并等客户端收到请求。"""
    task = asyncio.create_task(server.link.shot(device.id, _shot()))
    assert await _recv(ws) == _shot()
    return task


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
    device = await _device(db)
    image = JPEG + bytes(range(256)) * 4000
    parts = [image[i : i + 32768] for i in range(0, len(image), 32768)]
    assert len(parts) > 3
    limits = LinkLimits(messages_per_minute=3)
    async with _serving(db, tmp_path, limits) as server:
        ws = await _online(server, device)  # auth + sync 用掉 2 条
        task = await _shooting(server, device, ws)
        with pytest.raises(ShotBusy):
            await server.link.shot(device.id, _shot("r2"))
        for index, part in enumerate(parts):
            await _send(ws, _chunk(part, index, len(parts)))
        assert await asyncio.wait_for(task, TIMEOUT) == image
        # 请求结束后的块计数：第 3 条放过，第 4 条超限
        await _send(ws, _chunk(JPEG))
        await _send(ws, _chunk(JPEG))
        assert await _close_code(ws) == 4429


async def test_chunks_for_another_request_are_counted(db, tmp_path) -> None:
    device = await _device(db)
    limits = LinkLimits(messages_per_minute=3)
    async with _serving(db, tmp_path, limits) as server:
        ws = await _online(server, device)
        task = await _shooting(server, device, ws)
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
    device = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, device)
        task = await _shooting(server, device, ws)
        for chunk in chunks:
            await _send(ws, chunk)
        with pytest.raises(ShotFailed):
            await asyncio.wait_for(task, TIMEOUT)
        # 连接还在，可以再来一次
        task = await _shooting(server, device, ws)
        await _send(ws, _chunk(JPEG))
        assert await asyncio.wait_for(task, TIMEOUT) == JPEG
        await ws.close()


async def test_shot_error_reaches_the_waiter(db, tmp_path) -> None:
    device = await _device(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, device)
        task = await _shooting(server, device, ws)
        await _send(ws, ShotError(request_id="other", message="不相干"))
        await _send(ws, ShotError(request_id="r1", message="电脑锁屏了"))
        with pytest.raises(ShotFailed) as info:
            await asyncio.wait_for(task, TIMEOUT)
        assert info.value.message == "电脑锁屏了"
        await ws.close()


@pytest.mark.parametrize("how", ["timeout", "disconnect", "close", "cancel"])
async def test_waiter_is_released(db, tmp_path, how) -> None:
    device = await _device(db)
    limits = LinkLimits(shot_timeout=0.3 if how == "timeout" else TIMEOUT * 4)
    async with _serving(db, tmp_path, limits) as server:
        with pytest.raises(DeviceOffline):
            await server.link.shot(device.id, _shot())
        ws = await _online(server, device)
        task = await _shooting(server, device, ws)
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

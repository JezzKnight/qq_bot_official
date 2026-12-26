"""组装与启停；最后一例走真实 TLS 连接。"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl

import pytest
from websockets.asyncio.client import connect

from qq_bot.pc import store
from qq_bot.pc.binding import Identity, hash_secret
from qq_bot.pc.config import PcConfig, load_pc_config
from qq_bot.pc.protocol import (
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResult,
    Attachment,
    Auth,
    Bindings,
    Event,
    JobAck,
    JobReport,
    JobState,
    JobUpdate,
    Ready,
    Sync,
    parse_server_message,
)
from qq_bot.pc.runtime import DISABLED, NOT_STARTED, PcRuntime
from qq_bot.pc.service import PcRequest

ALICE = Identity("bot1", "", "alice-openid")
ALICE_G1 = Identity("bot1", "group-one", "alice-openid")
TIMEOUT = 5


def _request(args: str = "", who: Identity = ALICE) -> PcRequest:
    return PcRequest(who, "m1", args)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _config(tmp_path, port: int) -> PcConfig:
    return PcConfig(
        enabled=True,
        public_address=f"127.0.0.1:{port}",
        listen_host="127.0.0.1",
        listen_port=port,
        data_dir=tmp_path,
    )


async def _no_pool():
    pytest.fail("关闭时不应该连数据库")


async def test_disabled_does_not_listen(tmp_path) -> None:
    port = _free_port()
    env = {
        "PC_ENABLED": "false",
        "PC_LISTEN_HOST": "127.0.0.1",
        "PC_LISTEN_PORT": str(port),
        "PC_DATA_DIR": str(tmp_path),
    }
    runtime = PcRuntime(load_config=lambda: load_pc_config(env), get_pool=_no_pool)
    await runtime.start()
    with pytest.raises(OSError):
        await asyncio.open_connection("127.0.0.1", port)
    assert (await runtime.handle(_request())).text == DISABLED
    assert (await runtime.handle(_request(who=ALICE_G1))).text == DISABLED
    runtime.bot_connected("bot1")
    await runtime.close()
    assert list(tmp_path.iterdir()) == []


async def test_port_in_use_is_reported_not_raised(db, tmp_path) -> None:
    async def pool():
        return db

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        config = _config(tmp_path, sock.getsockname()[1])
        runtime = PcRuntime(load_config=lambda: config, get_pool=pool)
        await runtime.start()
        assert (await runtime.handle(_request())).text == NOT_STARTED
    # 端口释放后，下一条指令重试启动成功
    assert (await runtime.handle(_request())).text != NOT_STARTED
    await runtime.close()


@pytest.mark.parametrize(
    ("address", "enabled"),
    [
        ("203.0.113.5:8765", True),
        ("bot.example.com:443", True),
        ("[2001:db8::1]:8765", True),
        ("203.0.113.5", False),
        ("203.0.113.5:", False),
        ("203.0.113.5:0", False),
        ("203.0.113.5:65536", False),
        ("203.0.113.5:abc", False),
        (":8765", False),
        ("2001:db8::1:8765", False),
        ("wss://203.0.113.5:8765", False),
        ("203.0.113.5:8765/pc", False),
    ],
)
def test_public_address_needs_host_and_port(address, enabled) -> None:
    config = load_pc_config({"PC_ENABLED": "true", "PC_PUBLIC_ADDRESS": address})
    assert config.enabled is enabled


@pytest.mark.parametrize("trigger", ["command", "bot_connected"])
async def test_start_is_retried_once_database_is_ready(db, tmp_path, trigger) -> None:
    ready = False
    calls = 0

    async def pool():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0)
        return db if ready else None

    port = _free_port()
    runtime = PcRuntime(load_config=lambda: _config(tmp_path, port), get_pool=pool)
    await runtime.start()
    try:
        assert (await runtime.handle(_request())).text == NOT_STARTED
        assert runtime.link is None
        ready, calls = True, 0
        if trigger == "command":
            await asyncio.gather(runtime.handle(_request()), runtime.handle(_request()))
        else:
            runtime.bot_connected("bot1")
            for _ in range(500):
                if runtime.link is not None:
                    break
                await asyncio.sleep(0.01)
        assert runtime.link is not None
        assert calls == 1  # 并发触发只启动一次
    finally:
        await asyncio.wait_for(runtime.close(), 30)
    await runtime.handle(_request())
    assert runtime.link is None  # 关闭后不再重试
    assert calls == 1


class _Bot:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def send_to_c2c(self, openid, message, msg_id=None, msg_seq=None):  # noqa: ARG002
        data = message.data
        self.texts.append(
            data["markdown"].content if message.type == "markdown" else data["text"]
        )

    async def send_to_group(self, group_openid, message, msg_id=None, msg_seq=None):
        raise NotImplementedError


async def test_report_reaches_user_and_extensions_are_ignored(db, tmp_path) -> None:
    async def pool():
        return db

    bot = _Bot()
    port = _free_port()
    runtime = PcRuntime(
        load_config=lambda: _config(tmp_path, port),
        get_pool=pool,
        get_bot=lambda _bot_id: bot,
    )
    device = await store.register_device(db, "台式机", hash_secret("token"))
    assert device is not None
    binding = await store.add_binding(db, device.id, ALICE)
    assert isinstance(binding, store.Binding)
    await store.create_job(
        db,
        store.NewJob(
            "j1", device.id, binding.id, "demo", "示例任务", "start", {}, "origin"
        ),
    )
    await runtime.start()
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        async with connect(
            f"wss://127.0.0.1:{port}/pc/link",
            ssl=context,
            compression=None,
            proxy=None,
        ) as ws:
            auth = Auth(
                protocol=2, device_id=device.id, token="token", client_version="t"
            )
            await ws.send(auth.model_dump_json())
            for expected in (Ready, Bindings):
                raw = await asyncio.wait_for(ws.recv(), TIMEOUT)
                assert isinstance(parse_server_message(raw), expected)
            await ws.send(Sync(programs=[], jobs=[]).model_dump_json())
            event = Event(event_id="e", program="demo", title="t", text="x", at=0)
            await ws.send(json.dumps(event.model_dump()))
            report = JobReport(
                job_id="j1",
                program="demo",
                action="start",
                state=JobState.SUCCEEDED,
                seq=1,
                started_at=0.0,
                attachments=[
                    Attachment(id="a", name="n", mime="m", size=1, sha256="s")
                ],
            )
            await ws.send(JobUpdate(job=report).model_dump_json())
            ack = parse_server_message(await asyncio.wait_for(ws.recv(), TIMEOUT))
            assert isinstance(ack, JobAck)
            for _ in range(500):
                if bot.texts:
                    break
                await asyncio.sleep(0.01)
    finally:
        await asyncio.wait_for(runtime.close(), 30)
    assert len(bot.texts) == 1
    assert bot.texts[0].startswith("**台式机 示例任务 跑完了")
    job = await store.get_job(db, "j1")
    assert job is not None
    assert job.state is JobState.SUCCEEDED


@pytest.mark.parametrize("connected", [False, True])
async def test_approval_is_asked_or_refused(db, tmp_path, connected) -> None:
    bot = _Bot()

    async def pool():
        return db

    port = _free_port()
    runtime = PcRuntime(
        load_config=lambda: _config(tmp_path, port),
        get_pool=pool,
        get_bot=lambda _bot_id: bot if connected else None,
    )
    device = await store.register_device(db, "台式机", hash_secret("token"))
    assert device is not None
    binding = await store.add_binding(db, device.id, ALICE)
    assert isinstance(binding, store.Binding)
    await store.create_job(
        db,
        store.NewJob("j1", device.id, binding.id, "ai", "AI 操作", "ask", {}, "m"),
    )
    await runtime.start()
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        async with connect(
            f"wss://127.0.0.1:{port}/pc/link",
            ssl=context,
            compression=None,
            proxy=None,
        ) as ws:
            auth = Auth(
                protocol=2, device_id=device.id, token="token", client_version="t"
            )
            await ws.send(auth.model_dump_json())
            for expected in (Ready, Bindings):
                raw = await asyncio.wait_for(ws.recv(), TIMEOUT)
                assert isinstance(parse_server_message(raw), expected)
            await ws.send(Sync(programs=[], jobs=[]).model_dump_json())
            ask = ApprovalRequest(
                request_id="q1", job_id="j1", subject="画图", expires_at=1e10
            )
            await ws.send(ask.model_dump_json())
            if connected:
                for _ in range(500):
                    if bot.texts:
                        break
                    await asyncio.sleep(0.01)
                assert "想使用「画图」" in bot.texts[0]
            else:
                raw = await asyncio.wait_for(ws.recv(), TIMEOUT)
                result = parse_server_message(raw)
                assert isinstance(result, ApprovalResult)
                assert result.decision is ApprovalDecision.UNDELIVERABLE
    finally:
        await asyncio.wait_for(runtime.close(), 30)

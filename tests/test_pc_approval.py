"""``/pc ai`` 的授权询问：内存簿子（假时钟）与连接服务（真实 PostgreSQL 与 TLS）。"""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_pc_link import (
    ALICE,
    ALICE_G1,
    ALICE_G2,
    BOB,
    BOB_G1,
    _binding,
    _close_code,
    _device,
    _eventually,
    _expect,
    _job,
    _online,
    _report,
    _send,
    _serving,
    _silent,
)

from qq_bot.pc import store
from qq_bot.pc.approval import MAX_TTL, ApprovalBook, PendingApproval
from qq_bot.pc.binding import Identity
from qq_bot.pc.link import BindingRevoked, DeviceOffline
from qq_bot.pc.protocol import (
    PAIR_CODE_ALPHABET,
    ApprovalCancel,
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResult,
    Bindings,
    CloseCode,
    JobAck,
    JobState,
    JobUpdate,
    Source,
    Stop,
    Unbind,
)

NOW = 1_000_000.0


def _ask(job_id: str, request_id: str = "q1", expires_at: float = 1e10):
    return ApprovalRequest(
        request_id=request_id, job_id=job_id, subject="画图", expires_at=expires_at
    )


def _result(
    pending: PendingApproval, decision: ApprovalDecision = ApprovalDecision.ALLOW
) -> ApprovalResult:
    return ApprovalResult(
        request_id=pending.request_id,
        job_id=pending.job_id,
        decision=decision,
        source=Source(kind=pending.binding.identity.kind, tail="x"),
    )


class _Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


async def _world(db, identity: Identity = ALICE):
    pc = await _device(db, identity)
    binding = await _binding(db, identity, pc)
    job_id = await _job(db, binding, f"m-{pc.id}")
    job = await store.get_job(db, job_id)
    assert job is not None
    return pc, binding, job


# ── 簿子 ──────────────────────────────────────────────────


async def test_book_code_and_single_use(db) -> None:
    _, binding, job = await _world(db, ALICE_G1)
    book = ApprovalBook(_Clock())
    pending = book.open(job, binding, _ask(job.id))
    assert pending is not None
    assert len(pending.code) == 4
    assert set(pending.code) <= set(PAIR_CODE_ALPHABET)
    assert (pending.job_id, pending.device_id, pending.subject, pending.sequence) == (
        job.id,
        binding.device.id,
        "画图",
        0,
    )
    assert book.pending(binding.id) is pending

    wrong = "2222" if pending.code != "2222" else "3333"
    assert book.take(ALICE_G1, wrong) is None
    # 群里别人、同一人在别的群或私聊、另一个机器人
    other_bot = Identity("bot2", ALICE_G1.group_openid, ALICE_G1.openid)
    for stranger in (BOB_G1, ALICE_G2, ALICE, other_bot):
        assert book.take(stranger, pending.code) is None
    assert book.take(ALICE_G1, f" {pending.code.lower()} ") is pending
    assert book.take(ALICE_G1, pending.code) is None
    assert book.pending(binding.id) is None


@pytest.mark.parametrize(
    ("asked", "lasts"), [(1e10, MAX_TTL), (NOW + 60, 60.0), (NOW + MAX_TTL, MAX_TTL)]
)
async def test_book_expiry_takes_the_shorter(db, asked, lasts) -> None:
    _, binding, job = await _world(db)
    clock = _Clock()
    book = ApprovalBook(clock)
    pending = book.open(job, binding, _ask(job.id, expires_at=asked))
    assert pending is not None
    assert pending.expires_at == NOW + lasts
    clock.now = NOW + lasts - 1
    assert book.pending(binding.id) is pending
    clock.now = NOW + lasts
    assert book.pending(binding.id) is None
    assert book.take(ALICE, pending.code) is None
    # 过期的不占位置
    assert book.open(job, binding, _ask(job.id, "q2")) is not None


async def test_book_one_pending_per_device_and_sequence(db) -> None:
    _, binding, job = await _world(db)
    book = ApprovalBook(_Clock())
    assert book.open(job, binding, _ask(job.id)) is not None
    assert book.open(job, binding, _ask(job.id, "q2")) is None
    assert book.open(job, binding, _ask(job.id, "late", expires_at=NOW)) is None
    assert book.cancel(binding.device.id, "q1")
    second = book.open(job, binding, _ask(job.id, "q2"))
    assert second is not None
    assert second.sequence == 1


@pytest.mark.parametrize("how", ["job", "device", "binding", "cancel"])
async def test_book_drops(db, how) -> None:
    _, binding, job = await _world(db)
    _, other_binding, other = await _world(db, BOB)
    book = ApprovalBook(_Clock())
    pending = book.open(job, binding, _ask(job.id))
    kept = book.open(other, other_binding, _ask(other.id))
    assert pending is not None
    # 别的设备用同样的 request_id 取消不到
    assert not book.cancel(other_binding.device.id + 99, "q1")
    if how == "job":
        book.drop_job(job.id)
    elif how == "device":
        book.drop_device(binding.device.id)
    elif how == "binding":
        book.drop_binding(binding.id)
    else:
        assert book.cancel(binding.device.id, "q1")
    assert book.take(ALICE, pending.code) is None
    assert book.pending(other_binding.id) is kept


# ── 连接服务 ──────────────────────────────────────────────


async def _asking(server, ws, binding, job_id: str, request_id: str = "q1"):
    """客户端发询问，等服务端记下来。"""
    await _send(ws, _ask(job_id, request_id))

    def recorded() -> bool:
        pending = server.link.pending_approval(binding.id)
        return pending is not None and pending.request_id == request_id

    await _eventually(recorded)
    pending = server.link.pending_approval(binding.id)
    assert pending is not None
    return pending


async def _refused(ws, request_id: str = "q1") -> ApprovalResult:
    result = await _expect(ws, ApprovalResult)
    assert (result.request_id, result.decision) == (
        request_id,
        ApprovalDecision.UNDELIVERABLE,
    )
    return result


@pytest.mark.parametrize("decision", [ApprovalDecision.ALLOW, ApprovalDecision.DENY])
async def test_answer_reaches_the_computer(db, tmp_path, decision) -> None:
    pc, binding, job = await _world(db, ALICE_G1)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _asking(server, ws, binding, job.id)
        await _eventually(lambda: server.events.asked == [pending])
        assert server.link.take_approval(BOB_G1, pending.code) is None
        [still_open] = server.events.still_open
        assert still_open()
        assert server.link.take_approval(ALICE_G1, pending.code) is pending
        assert not still_open()
        await server.link.answer(pending.binding, _result(pending, decision))
        result = await _expect(ws, ApprovalResult)
        assert (result.request_id, result.job_id, result.decision) == (
            "q1",
            job.id,
            decision,
        )
        await ws.close()


@pytest.mark.parametrize("failure", [False, RuntimeError("boom")])
async def test_undeliverable_when_nobody_can_be_asked(db, tmp_path, failure) -> None:
    pc, binding, job = await _world(db, ALICE_G1)
    async with _serving(db, tmp_path) as server:
        server.events.deliverable = failure
        ws = await _online(server, pc)
        await _send(ws, _ask(job.id))
        result = await _refused(ws)
        assert result.source == Source(kind=ALICE_G1.kind, tail=ALICE_G1.tail)
        assert server.link.pending_approval(binding.id) is None
        await ws.close()


@pytest.mark.parametrize("job_id", ["nope", "bad\x00id"])
async def test_unknown_job_is_undeliverable(db, tmp_path, job_id) -> None:
    pc, binding, _ = await _world(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        await _send(ws, _ask(job_id))
        assert (await _refused(ws)).source.tail == ""
        assert server.link.pending_approval(binding.id) is None
        assert server.events.asked == []
        await ws.close()


async def test_other_device_cannot_ask_or_cancel(db, tmp_path) -> None:
    pc, binding, job = await _world(db)
    other, other_binding, _ = await _world(db, BOB)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        intruder = await _online(server, other)
        await _send(intruder, _ask(job.id))
        # 回应里不能带出别人的身份
        assert (await _refused(intruder)).source.tail == ""
        assert server.link.pending_approval(binding.id) is None
        assert server.link.pending_approval(other_binding.id) is None

        pending = await _asking(server, ws, binding, job.id)
        await _send(intruder, ApprovalCancel(request_id="q1"))
        await _silent(intruder)
        assert server.link.pending_approval(binding.id) is pending
        await ws.close()
        await intruder.close()


async def test_second_ask_and_repeated_frame(db, tmp_path) -> None:
    pc, binding, job = await _world(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _asking(server, ws, binding, job.id)
        await _send(ws, _ask(job.id))  # 同一帧重复：忽略
        await _send(ws, _ask(job.id, "q2"))
        await _refused(ws, "q2")
        assert server.link.pending_approval(binding.id) is pending
        assert len(server.events.asked) == 1
        await ws.close()


async def test_replayed_allow_does_not_answer_the_next_ask(db, tmp_path) -> None:
    pc, binding, job = await _world(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        first = await _asking(server, ws, binding, job.id)
        assert server.link.take_approval(ALICE, first.code) is first
        await server.link.answer(binding, _result(first))
        await _expect(ws, ApprovalResult)
        second = await _asking(server, ws, binding, job.id, "q2")
        assert second.code != first.code or second.request_id != first.request_id
        if second.code != first.code:
            assert server.link.take_approval(ALICE, first.code) is None
        assert server.link.pending_approval(binding.id) is second
        await ws.close()


async def test_finished_job_cannot_ask_and_report_voids_the_ask(db, tmp_path) -> None:
    pc, binding, job = await _world(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _asking(server, ws, binding, job.id)
        await _send(ws, JobUpdate(job=_report(job.id, 1, JobState.FAILED)))
        await _expect(ws, JobAck)
        assert server.link.take_approval(ALICE, pending.code) is None
        await _send(ws, _ask(job.id, "q2"))
        await _refused(ws, "q2")
        await ws.close()


async def test_client_cancel(db, tmp_path) -> None:
    pc, binding, job = await _world(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _asking(server, ws, binding, job.id)
        await _send(ws, ApprovalCancel(request_id="q1"))
        await _eventually(lambda: server.link.pending_approval(binding.id) is None)
        assert server.link.take_approval(ALICE, pending.code) is None
        await ws.close()


async def test_stop_voids_the_ask(db, tmp_path) -> None:
    pc, binding, job = await _world(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _asking(server, ws, binding, job.id)
        await _eventually(lambda: server.events.asked == [pending])
        [still_open] = server.events.still_open
        assert still_open()
        await server.link.stop(binding, job.id)
        await _expect(ws, Stop)
        assert not still_open()
        assert server.link.take_approval(ALICE, pending.code) is None
        # 停止失败后任务还能再问：序号不能复用，否则被平台当成重复消息
        again = await _asking(server, ws, binding, job.id, "q2")
        assert again.sequence == 1
        await ws.close()


@pytest.mark.parametrize("where", ["chat", "computer"])
async def test_unbind_voids_the_ask(db, tmp_path, where) -> None:
    pc, binding, job = await _world(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _asking(server, ws, binding, job.id)
        if where == "chat":
            assert await server.link.unbind(binding)
        else:
            await _send(ws, Unbind(binding_id=binding.id))
        await _expect(ws, Bindings)
        assert server.link.take_approval(ALICE, pending.code) is None
        with pytest.raises(BindingRevoked):
            await server.link.answer(binding, _result(pending))
        await _silent(ws)
        await ws.close()


async def test_disconnect_voids_the_ask(db, tmp_path) -> None:
    pc, binding, job = await _world(db)
    async with _serving(db, tmp_path) as server:
        ws = await _online(server, pc)
        pending = await _asking(server, ws, binding, job.id)
        await ws.close()
        await _eventually(lambda: pc.id not in server.link._current)
        assert server.link.take_approval(ALICE, pending.code) is None
        with pytest.raises(DeviceOffline):
            await server.link.answer(binding, _result(pending))


async def test_reconnect_voids_old_ask_but_keeps_the_new_one(db, tmp_path) -> None:
    pc, binding, job = await _world(db)
    async with _serving(db, tmp_path) as server:
        old = await _online(server, pc)
        stale = await _asking(server, old, binding, job.id)
        new = await _online(server, pc, [_report(job.id, 1, JobState.RUNNING)])
        assert server.link.take_approval(ALICE, stale.code) is None
        fresh = await _asking(server, new, binding, job.id, "q2")
        # 旧连接收尾不能带走新连接的询问
        assert await _close_code(old) == CloseCode.REPLACED
        await _silent(new)
        assert server.link.pending_approval(binding.id) == replace(fresh)
        await new.close()

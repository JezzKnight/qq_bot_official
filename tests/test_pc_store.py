"""设备与任务存储（真实 PostgreSQL）。"""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal

import pytest

from qq_bot.pc import store
from qq_bot.pc.binding import Identity
from qq_bot.pc.pricing import Quote
from qq_bot.pc.protocol import (
    MAX_BINDINGS,
    JobReport,
    JobState,
    JobUsage,
    UsageBucket,
)

ALICE = Identity("bot1", "", "alice")
BOB = Identity("bot1", "", "bob")
WEEK = timedelta(days=7)


async def _bind(
    db, identity: Identity = ALICE, name: str = "台式机", token: str = "h"
) -> store.Binding:
    device = await store.register_device(db, name, token)
    assert device is not None
    return await _add(db, device.id, identity)


async def _add(db, device_id: int, identity: Identity) -> store.Binding:
    binding = await store.add_binding(db, device_id, identity)
    assert isinstance(binding, store.Binding), binding
    return binding


def _new_job(
    binding: store.Binding, message_id: str = "m1", *, is_ai: bool = False
) -> store.NewJob:
    return store.NewJob(
        id=store.job_id_for("bot1", message_id),
        device_id=binding.device.id,
        binding_id=binding.id,
        program="备份",
        title="备份工具",
        action="start",
        params={"keep": 3, "full": True},
        origin_msg_id=message_id,
        is_ai=is_ai,
    )


def _report(job_id: str, seq: int, state: JobState, detail: str = "") -> JobReport:
    return JobReport(
        job_id=job_id,
        program="备份",
        action="start",
        state=state,
        detail=detail,
        seq=seq,
        started_at=0.0,
    )


async def _age(db, job_id: str, seconds: int) -> None:
    await db.execute(
        "UPDATE pc_jobs SET created_at = now() - make_interval(secs => $2) WHERE id=$1",
        job_id,
        seconds,
    )


def _usage(*, complete: bool = True) -> JobUsage:
    return JobUsage(
        version=1,
        coverage="complete" if complete else "partial",
        steps_seen=1 if complete else 2,
        steps_counted=1,
        buckets=[
            UsageBucket(
                provider="deepseek",
                model="flash",
                hour_utc="2026-12-27T03:00:00Z",
                input_uncached=100,
                input_cached=0,
                cache_write=0,
                output=50,
                total=150,
            )
        ],
    )


def _quote_monkeypatch(
    monkeypatch,
    *,
    amount: Decimal | None = Decimal("0.12"),
    snapshot: dict[str, object] | None = None,
) -> list[JobUsage | None]:
    calls: list[JobUsage | None] = []
    saved = {"version": 1, "status": "ok"} if snapshot is None else snapshot

    def quote(usage: JobUsage | None) -> Quote:
        calls.append(usage)
        return Quote(amount_cny=amount, snapshot=saved)

    monkeypatch.setattr(store.pricing, "quote_usage", quote)
    return calls


@pytest.mark.parametrize(
    "stranger",
    [
        BOB,
        Identity("bot2", "", "alice"),
        Identity("bot1", "group1", "alice"),
    ],
)
async def test_bindings_are_isolated_by_all_three_fields(db, stranger) -> None:
    binding = await _bind(db)
    job = _new_job(binding)
    await store.create_job(db, job)
    await store.apply_report(db, binding.device.id, _report(job.id, 1, JobState.FAILED))
    await store.set_notify_state(db, job.id, store.NotifyState.FAILED)

    assert await store.list_bindings(db, stranger) == []
    assert await store.latest_jobs(db, stranger) == []
    assert await store.failed_notifications(db, stranger) == []
    assert await store.delete_binding(db, binding.id, stranger) is False
    assert await store.list_bindings(db, ALICE) == [
        (await store.device_bindings(db, binding.device.id))[0]
    ]
    assert [j.id for j in await store.failed_notifications(db, ALICE)] == [job.id]


async def test_group_identities_of_one_openid_do_not_mix(db) -> None:
    first = Identity("bot1", "group1", "alice")
    second = Identity("bot1", "group2", "alice")
    binding = await _bind(db, first)

    assert [b.id for b in await store.list_bindings(db, first)] == [binding.id]
    assert await store.list_bindings(db, second) == []
    assert await store.list_bindings(db, ALICE) == []


async def test_one_device_holds_several_identities(db) -> None:
    private = await _bind(db)
    group = await _add(db, private.device.id, Identity("bot1", "g1", "alice"))
    other = await _add(db, private.device.id, BOB)

    listed = await store.device_bindings(db, private.device.id)
    assert [b.id for b in listed] == [private.id, group.id, other.id]
    assert [b.identity for b in listed] == [ALICE, group.identity, BOB]

    assert await store.delete_binding(db, group.id, group.identity) is True
    assert await store.delete_binding(db, group.id, group.identity) is False
    listed = await store.device_bindings(db, private.device.id)
    assert [b.id for b in listed] == [private.id, other.id]


async def test_device_can_only_remove_its_own_bindings(db) -> None:
    mine = await _bind(db)
    theirs = await _bind(db, BOB)

    assert not await store.delete_device_binding(db, theirs.id, mine.device.id)
    assert await store.delete_device_binding(db, mine.id, mine.device.id)

    assert await store.list_bindings(db, ALICE) == []
    assert [b.id for b in await store.list_bindings(db, BOB)] == [theirs.id]
    # 设备和令牌保留，可以立即重新绑定
    assert await store.authenticate(db, mine.device.id, "h") is not None


async def test_already_bound_and_same_name_are_refused(db) -> None:
    binding = await _bind(db, name="PC")
    twin = await store.register_device(db, "pc", "h2")
    assert twin is not None

    for check in (store.check_binding, store.add_binding):
        assert await check(db, binding.device.id, ALICE) is (
            store.BindRefusal.ALREADY_BOUND
        )
        assert await check(db, twin.id, ALICE) is store.BindRefusal.SAME_NAME
    # 别人名下、别的会话不受影响
    assert await store.check_binding(db, twin.id, BOB) is None
    await _add(db, twin.id, Identity("bot1", "g1", "alice"))


async def test_sixth_device_is_refused(db) -> None:
    for index in range(store.MAX_DEVICES):
        await _bind(db, name=f"pc{index}")
    extra = await store.register_device(db, "pc5", "h")
    assert extra is not None

    for check in (store.check_binding, store.add_binding):
        assert await check(db, extra.id, ALICE) is store.BindRefusal.DEVICE_LIMIT
    assert len(await store.list_bindings(db, ALICE)) == 5


async def test_device_takes_at_most_twenty_bindings(db) -> None:
    device = await store.register_device(db, "台式机", "h")
    assert device is not None
    for index in range(MAX_BINDINGS):
        await _add(db, device.id, Identity("bot1", f"g{index}", "alice"))

    for check in (store.check_binding, store.add_binding):
        assert await check(db, device.id, BOB) is store.BindRefusal.BINDING_LIMIT
    assert len(await store.device_bindings(db, device.id)) == MAX_BINDINGS


async def test_concurrent_binds_respect_the_device_limit(db) -> None:
    devices = [await store.register_device(db, f"pc{i}", "h") for i in range(7)]

    results = await asyncio.gather(
        *(store.add_binding(db, device.id, ALICE) for device in devices if device)
    )

    assert sum(isinstance(r, store.Binding) for r in results) == store.MAX_DEVICES
    assert results.count(store.BindRefusal.DEVICE_LIMIT) == 2


async def test_binding_a_removed_device_raises(db) -> None:
    with pytest.raises(store.DeviceGoneError):
        await store.add_binding(db, 999, ALICE)


async def test_unbound_devices_are_capped(db, monkeypatch) -> None:
    monkeypatch.setattr(store, "MAX_UNBOUND_DEVICES", 2)
    first = await store.register_device(db, "a", "h")
    assert first is not None
    assert await store.register_device(db, "b", "h") is not None
    assert await store.register_device(db, "c", "h") is None

    # 绑定过的不占名额
    await _add(db, first.id, ALICE)
    assert await store.register_device(db, "c", "h") is not None


async def _unseen(db, device_id: int, days: int) -> None:
    await db.execute(
        "UPDATE pc_devices SET last_seen_at = now() - make_interval(days => $2)"
        " WHERE id=$1",
        device_id,
        days,
    )


async def test_purge_removes_only_old_offline_unbound_devices(db) -> None:
    bound = await _bind(db)
    ids = []
    for name in ("old", "online", "recent"):
        device = await store.register_device(db, name, "h")
        assert device is not None
        ids.append(device.id)
    old, online, recent = ids
    for device_id in (bound.device.id, old, online):
        await _unseen(db, device_id, 8)
    await _unseen(db, recent, 6)

    assert await store.purge_unbound(db, WEEK, {online}) == 1

    rows = await db.fetch("SELECT id FROM pc_devices ORDER BY id")
    assert [r["id"] for r in rows] == [bound.device.id, online, recent]


async def test_add_binding_refreshes_last_seen(db) -> None:
    device = await store.register_device(db, "a", "h")
    assert device is not None
    await _unseen(db, device.id, 8)

    binding = await _add(db, device.id, ALICE)

    assert binding.device.last_seen_at is not None
    assert binding.bound_at - binding.device.last_seen_at < timedelta(seconds=1)


async def test_purge_waits_for_a_binding_in_progress(db) -> None:
    device = await store.register_device(db, "a", "h")
    assert device is not None
    await _unseen(db, device.id, 8)

    # 与 add_binding 相同的顺序：先刷新设备行，再插入绑定
    async with db.acquire() as conn:
        async with conn.transaction():
            await conn.execute(
                "UPDATE pc_devices SET last_seen_at=now() WHERE id=$1", device.id
            )
            await conn.execute(
                "INSERT INTO pc_bindings (device_id, bot_id, openid)"
                " VALUES ($1, 'bot1', 'alice')",
                device.id,
            )
            purge = asyncio.create_task(store.purge_unbound(db, WEEK, set()))
            await asyncio.sleep(0.2)
            assert not purge.done()
        assert await asyncio.wait_for(purge, 5) == 0

    assert len(await store.list_bindings(db, ALICE)) == 1


async def test_duplicate_message_creates_one_job(db) -> None:
    binding = await _bind(db)

    assert await store.create_job(db, _new_job(binding)) is store.JobCreation.CREATED
    assert await store.create_job(db, _new_job(binding)) is store.JobCreation.DUPLICATE

    [job] = await store.latest_jobs(db, ALICE)
    assert job.state is JobState.PENDING
    assert job.params == {"keep": 3, "full": True}
    assert (job.device_name, job.binding_id, job.identity) == (
        "台式机",
        binding.id,
        ALICE,
    )
    assert await store.get_job(db, job.id) == job


async def test_job_needs_a_live_binding_of_that_device(db) -> None:
    binding = await _bind(db)
    other = await _bind(db, BOB)
    mismatched = store.NewJob(
        "x", other.device.id, binding.id, "p", "t", "start", {}, "m"
    )

    assert await store.create_job(db, mismatched) is store.JobCreation.REVOKED
    await store.delete_binding(db, binding.id, ALICE)
    assert await store.create_job(db, _new_job(binding)) is store.JobCreation.REVOKED
    assert await db.fetchval("SELECT count(*) FROM pc_jobs") == 0


async def test_unbinding_removes_only_that_bindings_jobs(db) -> None:
    mine = await _bind(db)
    theirs = await _add(db, mine.device.id, BOB)
    await store.create_job(db, _new_job(mine, "m1"))
    await store.create_job(db, _new_job(theirs, "m2"))

    await store.delete_binding(db, mine.id, ALICE)

    assert await store.get_job(db, store.job_id_for("bot1", "m1")) is None
    assert [j.identity for j in await store.latest_jobs(db, BOB)] == [BOB]


async def test_jobs_are_listed_per_binding_and_running_is_visible(db) -> None:
    mine = await _bind(db)
    theirs = await _add(db, mine.device.id, Identity("bot1", "g1", "alice"))
    job = _new_job(mine)
    await store.create_job(db, job)
    assert await store.running_binding(db, mine.device.id) is None

    await store.apply_report(db, mine.device.id, _report(job.id, 1, JobState.RUNNING))

    assert await store.running_binding(db, mine.device.id) == mine.id
    assert await store.latest_jobs(db, theirs.identity) == []
    await store.apply_report(db, mine.device.id, _report(job.id, 2, JobState.STOPPED))
    assert await store.running_binding(db, mine.device.id) is None


async def test_stale_seq_and_terminal_state_are_not_overwritten(db) -> None:
    binding = await _bind(db)
    device = binding.device
    job = _new_job(binding)
    await store.create_job(db, job)

    running = _report(job.id, 3, JobState.RUNNING, "第三步")
    assert await store.apply_report(db, device.id, running) is not None
    stale = _report(job.id, 2, JobState.RUNNING, "第二步")
    assert await store.apply_report(db, device.id, stale) is None
    [current] = await store.latest_jobs(db, ALICE)
    assert current.detail == "第三步"

    done = await store.apply_report(
        db, device.id, _report(job.id, 4, JobState.SUCCEEDED)
    )
    assert done is not None
    assert done.finished_at is not None
    assert done.finished_at >= done.created_at
    assert done.notify_state is store.NotifyState.PENDING
    assert [j.id for j in await store.undelivered(db, "bot1")] == [job.id]

    late = _report(job.id, 5, JobState.RUNNING)
    assert await store.apply_report(db, device.id, late) is None
    [current] = await store.latest_jobs(db, ALICE)
    assert current.state is JobState.SUCCEEDED


async def test_other_device_cannot_update_job(db) -> None:
    mine = await _bind(db)
    theirs = await _bind(db, BOB)
    job = _new_job(mine)
    await store.create_job(db, job)

    report = _report(job.id, 1, JobState.FAILED)

    assert await store.apply_report(db, theirs.device.id, report) is None
    assert await store.reject_job(db, theirs.device.id, job.id, "x") is None
    [current] = await store.latest_jobs(db, ALICE)
    assert current.state is JobState.PENDING


async def test_rejected_request_does_not_hide_running_job(db) -> None:
    binding = await _bind(db)
    device = binding.device
    running = _new_job(binding, "m1")
    refused = _new_job(binding, "m2")
    await store.create_job(db, running)
    await store.apply_report(db, device.id, _report(running.id, 1, JobState.RUNNING))
    await store.create_job(db, refused)

    rejected = await store.reject_job(db, device.id, refused.id, "忙")

    assert rejected is not None
    assert rejected.notify_state is store.NotifyState.NONE
    assert [j.id for j in await store.latest_jobs(db, ALICE)] == [running.id]


async def test_reconcile_closes_only_old_unreported_jobs(db) -> None:
    binding = await _bind(db)
    device = binding.device
    old = _new_job(binding, "old")
    known = _new_job(binding, "known")
    fresh = _new_job(binding, "fresh")
    for job in (old, known, fresh):
        await store.create_job(db, job)
    await _age(db, old.id, 60)
    await _age(db, known.id, 60)
    await _age(db, fresh.id, 5)

    closed = await store.close_missing_jobs(db, device.id, {known.id})

    assert [(j.id, j.state) for j in closed] == [(old.id, JobState.LOST)]
    assert closed[0].notify_state is store.NotifyState.PENDING


async def test_failed_notification_is_listed_until_marked_sent(db) -> None:
    binding = await _bind(db)
    device = binding.device
    job = _new_job(binding)
    await store.create_job(db, job)
    await store.apply_report(db, device.id, _report(job.id, 1, JobState.FAILED))

    await store.set_notify_state(db, job.id, store.NotifyState.FAILED)

    assert await store.undelivered(db, "bot1") == []
    assert await store.failed_notifications(db, BOB) == []
    assert [j.id for j in await store.failed_notifications(db, ALICE)] == [job.id]
    await store.set_notify_state(db, job.id, store.NotifyState.SENT)
    assert await store.failed_notifications(db, ALICE) == []


async def test_close_unstarted_jobs_leaves_running_ones(db) -> None:
    binding = await _bind(db)
    pending = _new_job(binding, "m1")
    running = _new_job(binding, "m2")
    for job in (pending, running):
        await store.create_job(db, job)
    await store.apply_report(
        db, binding.device.id, _report(running.id, 1, JobState.RUNNING)
    )
    await _age(db, pending.id, 60)
    await _age(db, running.id, 60)

    closed = await store.close_unstarted_jobs(db, binding.device.id, set(), 30)

    assert [(j.id, j.identity) for j in closed] == [(pending.id, ALICE)]


async def test_terminal_report_stores_result_and_unverified(db) -> None:
    binding = await _bind(db)
    job = _new_job(binding)
    await store.create_job(db, job)
    created = await store.get_job(db, job.id)
    assert created is not None
    assert (created.result, created.unverified) == ("", False)
    assert (created.reply_msg_id, created.reply_at) == ("", None)

    report = _report(job.id, 1, JobState.SUCCEEDED).model_copy(
        update={"result": "完整结论\n第二段", "unverified": True}
    )
    done = await store.apply_report(db, binding.device.id, report)

    assert done is not None
    assert (done.result, done.unverified) == ("完整结论\n第二段", True)
    assert await store.get_job(db, job.id) == done
    assert await store.latest_jobs(db, ALICE) == [done]
    assert await store.undelivered(db, "bot1") == [done]


async def test_set_reply_only_touches_that_bindings_job(db) -> None:
    binding = await _bind(db)
    other = await _add(db, binding.device.id, BOB)
    job = _new_job(binding)
    await store.create_job(db, job)

    await store.set_reply(db, job.id, other.id, "stranger")
    untouched = await store.get_job(db, job.id)
    assert untouched is not None
    assert (untouched.reply_msg_id, untouched.reply_at) == ("", None)

    await store.set_reply(db, job.id, binding.id, "r1")
    first = await store.get_job(db, job.id)
    await store.set_reply(db, job.id, binding.id, "r2")
    second = await store.get_job(db, job.id)

    assert first is not None and second is not None
    assert first.reply_at is not None and second.reply_at is not None
    assert (first.reply_msg_id, second.reply_msg_id) == ("r1", "r2")
    assert second.reply_at >= first.reply_at
    assert second.origin_msg_id == "m1"


async def test_disconnected_ai_job_keeps_stats_across_reports(db, monkeypatch) -> None:
    binding = await _bind(db)
    job = _new_job(binding, is_ai=True)
    await store.create_job(db, job)
    calls = _quote_monkeypatch(monkeypatch)
    usage = _usage(complete=False)

    running = await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 1, JobState.RUNNING).model_copy(
            update={"duration_ms": 1500, "usage": usage}
        ),
    )
    assert running is not None
    assert (running.duration_ms, running.usage) == (1500, usage)
    assert (running.estimated_cost_cny, running.pricing_snapshot) == (None, None)

    progress = await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 2, JobState.RUNNING, "继续"),
    )
    assert progress is not None
    assert (progress.duration_ms, progress.usage) == (1500, usage)

    done = await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 3, JobState.INTERRUPTED).model_copy(
            update={"result": "断线前的结论"}
        ),
    )
    assert done is not None
    assert done.duration_ms == 1500
    assert done.usage == usage
    assert done.result == "断线前的结论"
    assert calls == [usage]
    assert done.estimated_cost_cny == Decimal("0.12")
    assert done.pricing_snapshot == {"version": 1, "status": "ok"}


async def test_duplicate_terminal_report_writes_once(db, monkeypatch) -> None:
    binding = await _bind(db)
    job = _new_job(binding, is_ai=True)
    await store.create_job(db, job)
    calls = _quote_monkeypatch(monkeypatch)
    report = _report(job.id, 2, JobState.SUCCEEDED).model_copy(
        update={"duration_ms": 2000, "usage": _usage(), "result": "完成"}
    )

    first = await store.apply_report(db, binding.device.id, report)
    second = await store.apply_report(db, binding.device.id, report)

    assert first is not None
    assert second is None
    assert len(calls) == 1
    assert first.notify_state is store.NotifyState.PENDING
    assert [j.id for j in await store.undelivered(db, "bot1")] == [job.id]
    assert await store.get_job(db, job.id) == first


async def test_terminal_state_cannot_be_replaced_by_later_report(
    db, monkeypatch
) -> None:
    binding = await _bind(db)
    job = _new_job(binding, is_ai=True)
    await store.create_job(db, job)
    usage = _usage()
    calls = _quote_monkeypatch(
        monkeypatch,
        amount=Decimal("0.12"),
        snapshot={"version": 1, "status": "ok"},
    )
    done = await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 1, JobState.SUCCEEDED).model_copy(
            update={"duration_ms": 1000, "usage": usage, "result": "成功"}
        ),
    )
    assert done is not None

    late = await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 2, JobState.FAILED, "迟到").model_copy(
            update={
                "duration_ms": 9999,
                "usage": _usage(complete=False),
                "result": "失败",
            }
        ),
    )

    assert late is None
    assert len(calls) == 1
    [current] = await store.latest_jobs(db, ALICE)
    assert current == done
    assert (current.state, current.result) == (JobState.SUCCEEDED, "成功")
    assert [j.id for j in await store.undelivered(db, "bot1")] == [job.id]


async def test_non_ai_job_ignores_usage_and_duration(db, monkeypatch) -> None:
    binding = await _bind(db)
    job = _new_job(binding)
    await store.create_job(db, job)

    def unexpected(usage: JobUsage | None) -> Quote:
        msg = f"非 AI 任务不应计价: {usage}"
        raise AssertionError(msg)

    monkeypatch.setattr(store.pricing, "quote_usage", unexpected)
    await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 1, JobState.RUNNING).model_copy(
            update={"duration_ms": 100, "usage": _usage()}
        ),
    )
    done = await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 2, JobState.SUCCEEDED).model_copy(
            update={
                "duration_ms": 500,
                "usage": _usage(),
                "result": "普通结果",
            }
        ),
    )

    assert done is not None
    assert done.result == "普通结果"
    assert done.is_ai is False
    assert (done.duration_ms, done.usage) == (None, None)
    assert (done.estimated_cost_cny, done.pricing_snapshot) == (None, None)


async def test_old_job_row_without_ai_columns_is_readable(db) -> None:
    binding = await _bind(db)
    await db.execute(
        "INSERT INTO pc_jobs (id, device_id, binding_id, program, title, action,"
        " state, summary, origin_msg_id)"
        " VALUES ('old', $1, $2, 'p', 't', 'a', 'succeeded', '旧结果', 'm')",
        binding.device.id,
        binding.id,
    )

    job = await store.get_job(db, "old")

    assert job is not None
    assert (job.summary, job.result, job.unverified) == ("旧结果", "", False)
    assert job.is_ai is False
    assert job.duration_ms is None
    assert job.usage is None
    assert job.estimated_cost_cny is None
    assert job.pricing_snapshot is None
    assert [item.id for item in await store.latest_jobs(db, ALICE)] == ["old"]


async def test_server_estimate_is_frozen_for_display(db, monkeypatch) -> None:
    binding = await _bind(db)
    job = _new_job(binding, is_ai=True)
    await store.create_job(db, job)
    usage = _usage()
    snapshot = {
        "version": 1,
        "status": "priced",
        "buckets": [{"provider": "deepseek", "model": "flash"}],
    }
    calls = _quote_monkeypatch(
        monkeypatch, amount=Decimal("1.2345678900"), snapshot=snapshot
    )

    done = await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 1, JobState.SUCCEEDED).model_copy(
            update={"duration_ms": 3000, "usage": usage, "result": "完成"}
        ),
    )

    assert done is not None
    assert calls == [usage]
    assert done.is_ai is True
    assert done.usage == usage
    assert done.estimated_cost_cny == Decimal("1.2345678900")
    assert done.pricing_snapshot == snapshot
    assert await store.get_job(db, job.id) == done
    assert await store.undelivered(db, "bot1") == [done]


async def test_pricing_failure_keeps_report_and_usage(db, monkeypatch) -> None:
    binding = await _bind(db)
    job = _new_job(binding, is_ai=True)
    await store.create_job(db, job)
    usage = _usage()

    def failing(usage: JobUsage | None) -> Quote:
        msg = f"费率表不可用: {usage}"
        raise RuntimeError(msg)

    monkeypatch.setattr(store.pricing, "quote_usage", failing)
    done = await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 1, JobState.FAILED).model_copy(
            update={"duration_ms": 800, "usage": usage, "result": "失败结论"}
        ),
    )

    assert done is not None
    assert (done.result, done.duration_ms, done.usage) == ("失败结论", 800, usage)
    assert done.estimated_cost_cny is None
    assert done.pricing_snapshot == {
        "version": 1,
        "status": "error",
        "reason": "pricing_failed",
    }
    assert done.notify_state is store.NotifyState.PENDING


async def test_terminal_report_without_usage_downgrades_reused_usage(
    db, monkeypatch
) -> None:
    binding = await _bind(db)
    job = _new_job(binding, is_ai=True)
    await store.create_job(db, job)
    calls = _quote_monkeypatch(monkeypatch)
    usage = _usage(complete=True)
    partial = usage.model_copy(update={"coverage": "partial"})

    running = await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 1, JobState.RUNNING).model_copy(
            update={"duration_ms": 1500, "usage": usage}
        ),
    )
    assert running is not None
    assert running.usage == partial

    done = await store.apply_report(
        db,
        binding.device.id,
        _report(job.id, 2, JobState.INTERRUPTED).model_copy(update={"result": "断线"}),
    )

    assert done is not None
    assert done.duration_ms == 1500
    assert done.usage == partial
    assert calls == [partial]
    assert done.estimated_cost_cny == Decimal("0.12")
    assert done.pricing_snapshot == {"version": 1, "status": "ok"}

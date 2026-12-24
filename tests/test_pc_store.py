"""设备与任务存储（真实 PostgreSQL）。"""

from __future__ import annotations

import pytest

from qq_bot.pc import store
from qq_bot.pc.binding import Owner
from qq_bot.pc.protocol import JobReport, JobState

ALICE = Owner("bot1", "alice")
BOB = Owner("bot1", "bob")


def _new_job(device_id: int, message_id: str = "m1") -> store.NewJob:
    return store.NewJob(
        id=store.job_id_for("bot1", message_id),
        device_id=device_id,
        program="备份",
        title="备份工具",
        action="start",
        params={"keep": 3, "full": True},
        origin_msg_id=message_id,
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


@pytest.mark.parametrize("stranger", [BOB, Owner("bot2", "alice")])
async def test_devices_are_isolated_by_owner_and_bot(db, stranger) -> None:
    device = await store.bind_device(db, ALICE, "台式机", "h1")
    await store.create_job(db, _new_job(device.id))

    assert await store.list_devices(db, stranger) == []
    assert await store.latest_jobs(db, stranger) == []
    assert await store.delete_device(db, stranger, "台式机") is None
    assert [d.id for d in await store.list_devices(db, ALICE)] == [device.id]


async def test_rebind_same_name_replaces_token(db) -> None:
    first = await store.bind_device(db, ALICE, "PC", "old")
    second = await store.bind_device(db, ALICE, "pc", "new")

    assert second.id == first.id
    assert await store.authenticate(db, first.id, "old") is None
    assert await store.authenticate(db, first.id, "new") is not None


async def test_sixth_device_is_rejected(db) -> None:
    for index in range(5):
        await store.bind_device(db, ALICE, f"pc{index}", "h")

    with pytest.raises(store.DeviceLimitError):
        await store.bind_device(db, ALICE, "pc5", "h")

    # 到上限后重装已有电脑仍然可以
    await store.bind_device(db, ALICE, "pc0", "h2")
    assert len(await store.list_devices(db, ALICE)) == 5


async def test_unbind_removes_device_and_jobs(db) -> None:
    device = await store.bind_device(db, ALICE, "台式机", "h")
    await store.create_job(db, _new_job(device.id))

    assert await store.delete_device(db, ALICE, "台式机") is not None
    assert await db.fetchval("SELECT count(*) FROM pc_jobs") == 0


async def test_duplicate_message_creates_one_job(db) -> None:
    device = await store.bind_device(db, ALICE, "台式机", "h")

    assert await store.create_job(db, _new_job(device.id)) is True
    assert await store.create_job(db, _new_job(device.id)) is False

    [job] = await store.latest_jobs(db, ALICE)
    assert job.state is JobState.PENDING
    assert job.params == {"keep": 3, "full": True}
    assert (job.device_name, job.owner) == ("台式机", ALICE)


async def test_stale_seq_and_terminal_state_are_not_overwritten(db) -> None:
    device = await store.bind_device(db, ALICE, "台式机", "h")
    job = _new_job(device.id)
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
    mine = await store.bind_device(db, ALICE, "台式机", "h")
    theirs = await store.bind_device(db, BOB, "台式机", "h")
    job = _new_job(mine.id)
    await store.create_job(db, job)

    report = _report(job.id, 1, JobState.FAILED)

    assert await store.apply_report(db, theirs.id, report) is None
    assert await store.reject_job(db, theirs.id, job.id, "x") is None
    [current] = await store.latest_jobs(db, ALICE)
    assert current.state is JobState.PENDING


async def test_rejected_request_does_not_hide_running_job(db) -> None:
    device = await store.bind_device(db, ALICE, "台式机", "h")
    running = _new_job(device.id, "m1")
    refused = _new_job(device.id, "m2")
    await store.create_job(db, running)
    await store.apply_report(db, device.id, _report(running.id, 1, JobState.RUNNING))
    await store.create_job(db, refused)

    rejected = await store.reject_job(db, device.id, refused.id, "忙")

    assert rejected is not None
    assert rejected.notify_state is store.NotifyState.NONE
    assert [j.id for j in await store.latest_jobs(db, ALICE)] == [running.id]


async def test_reconcile_closes_only_old_unreported_jobs(db) -> None:
    device = await store.bind_device(db, ALICE, "台式机", "h")
    old = _new_job(device.id, "old")
    known = _new_job(device.id, "known")
    fresh = _new_job(device.id, "fresh")
    for job in (old, known, fresh):
        await store.create_job(db, job)
    await _age(db, old.id, 60)
    await _age(db, known.id, 60)
    await _age(db, fresh.id, 5)

    closed = await store.close_missing_jobs(db, device.id, {known.id})

    assert [(j.id, j.state) for j in closed] == [(old.id, JobState.LOST)]
    assert closed[0].notify_state is store.NotifyState.PENDING


async def test_failed_notification_is_listed_until_marked_sent(db) -> None:
    device = await store.bind_device(db, ALICE, "台式机", "h")
    job = _new_job(device.id)
    await store.create_job(db, job)
    await store.apply_report(db, device.id, _report(job.id, 1, JobState.FAILED))

    await store.set_notify_state(db, job.id, store.NotifyState.FAILED)

    assert await store.undelivered(db, "bot1") == []
    assert await store.failed_notifications(db, BOB) == []
    assert [j.id for j in await store.failed_notifications(db, ALICE)] == [job.id]
    await store.set_notify_state(db, job.id, store.NotifyState.SENT)
    assert await store.failed_notifications(db, ALICE) == []

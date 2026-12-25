"""结果投递：真实 PostgreSQL + 假机器人、假时钟。"""

# ruff: noqa: RUF001 —— 断言里要写出替换后的全角字符

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta

import pytest
from nonebot.adapters.qq.exception import (
    ActionFailed,
    AuditException,
    NetworkError,
    RateLimitException,
)
from nonebot.drivers import Response

from qq_bot.pc import store
from qq_bot.pc.binding import BindTicket, Owner, hash_secret
from qq_bot.pc.notify import Notifier, result_markdown, utc_now
from qq_bot.pc.protocol import JobReport, JobState

ALICE = Owner("bot1", "alice-openid")


def _refused(code: int, status: int = 400) -> ActionFailed:
    kind = RateLimitException if status == 429 else ActionFailed
    return kind(Response(status, content=f'{{"code": {code}}}'.encode()))


class _Bot:
    def __init__(self, *failures: Exception | None) -> None:
        # 依次消费；用完之后全部成功
        self.failures = list(failures)
        self.types: list[str] = []
        self.sent: list[tuple[str, str, str | None, int | None]] = []

    async def send_to_c2c(self, openid, message, msg_id=None, msg_seq=None):
        self.types.append(message.type)
        text = (
            message.data["markdown"].content
            if message.type == "markdown"
            else message.data["text"]
        )
        self.sent.append((openid, text, msg_id, msg_seq))
        await asyncio.sleep(0)
        failure = self.failures.pop(0) if self.failures else None
        if failure is not None:
            raise failure


class _World:
    def __init__(self, pool, bot: _Bot | None) -> None:
        self.bot = bot
        self.offset = timedelta()
        self.sleeps: list[float] = []
        self.notifier = Notifier(
            pool,
            lambda _bot_id: self.bot,
            clock=lambda: utc_now() + self.offset,
            sleep=self._sleep,
        )

    @property
    def sent(self) -> list[tuple[str, str, str | None, int | None]]:
        assert self.bot is not None
        return self.bot.sent

    @property
    def types(self) -> list[str]:
        assert self.bot is not None
        return self.bot.types

    async def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        assert len(self.sleeps) < 20


async def _finished(pool, job_id: str = "j1") -> store.Job:
    device = await store.bind_device(pool, ALICE, "台式机", hash_secret("t"))
    await store.create_job(
        pool,
        store.NewJob(job_id, device.id, "demo", "示例任务", "start", {}, "origin"),
    )
    report = JobReport(
        job_id=job_id,
        program="demo",
        action="start",
        state=JobState.SUCCEEDED,
        summary="做了三件事",
        seq=1,
        started_at=0.0,
    )
    job = await store.apply_report(pool, device.id, report)
    assert job is not None
    return job


async def _state(pool, job_id: str = "j1") -> store.NotifyState:
    job = await store.get_job(pool, job_id)
    assert job is not None
    return job.notify_state


async def test_passive_within_window(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot())
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    ((openid, text, msg_id, seq),) = world.sent
    assert (openid, msg_id, seq) == (ALICE.user_openid, "origin", 100)
    assert text == "**台式机 示例任务 跑完了 用时 不到 1 分钟**\n\n- 做了三件事"
    assert world.types == ["markdown"]
    # 已发过的不再发
    await world.notifier.deliver(job)
    assert len(world.sent) == 1


async def test_active_after_window(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot())
    world.offset = timedelta(minutes=56)
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    ((_, _, msg_id, seq),) = world.sent
    assert (msg_id, seq) == (None, None)


@pytest.mark.parametrize("code", [40034128, 40034005, 304103, 40034024])
async def test_unusable_passive_falls_back_to_active(db, code) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(_refused(code)))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert [item[2] for item in world.sent] == ["origin", None]
    assert world.types == ["markdown", "markdown"]


@pytest.mark.parametrize(
    "failure", [_refused(40054005), _refused(304023, 202), AuditException("a")]
)
async def test_duplicate_and_auditing_count_as_sent(db, failure) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(failure))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert len(world.sent) == 1


@pytest.mark.parametrize("code", [40054013, 40034105, 1])
async def test_refusal_is_failed(db, code) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(_refused(code), _refused(code)))
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert world.types == ["markdown", "text"]
    assert await _state(db) is store.NotifyState.FAILED


@pytest.mark.parametrize(
    "failure",
    [NetworkError("x"), _refused(40034100), _refused(50055002), _refused(0, 429)],
)
async def test_passive_retries(db, failure) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(failure, failure))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert world.sleeps == [5, 30]
    assert [item[2] for item in world.sent] == ["origin"] * 3


async def test_retries_are_bounded(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(*[NetworkError("x")] * 10))
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert world.sleeps == [5, 30, 120]
    assert len(world.sent) == 4


async def test_active_network_error_is_not_resent(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(NetworkError("timeout")))
    world.offset = timedelta(hours=2)
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert len(world.sent) == 1
    assert world.sleeps == []


@pytest.mark.parametrize(("hours", "target"), [(0, ("origin", 100)), (2, (None, None))])
async def test_refused_markdown_falls_back_to_text(db, hours, target) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(_refused(1)))
    world.offset = timedelta(hours=hours)
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert world.types == ["markdown", "text"]
    assert [item[2:] for item in world.sent] == [target] * 2
    assert world.sent[1][1].endswith("不到 1 分钟\n做了三件事")


async def test_refused_markdown_stays_text_when_going_active(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(_refused(1), _refused(40034128)))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert world.types == ["markdown", "text", "text"]
    assert [item[2] for item in world.sent] == ["origin", "origin", None]


@pytest.mark.parametrize(
    ("failure", "hours"),
    [(NetworkError("x"), 2), (TimeoutError(), 2), (_refused(1, 500), 0)],
)
async def test_possibly_sent_markdown_is_not_resent_as_text(db, failure, hours) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(failure))
    world.offset = timedelta(hours=hours)
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert world.types == ["markdown"]


async def test_markdown_keeps_lines_and_neutralizes_syntax(db) -> None:
    job = replace(
        await _finished(db),
        device_name="my_pc<@1>",
        summary=(
            "完成 经验本×1 纽本×3\r\n镜牢 1/1 用时 44 分\n\n"
            "    # [点我](https://a.cn) **x** <@everyone> `c`\n"
            "- a\n1. b\n---\n进度 1.5 倍。"
        ),
    )
    assert result_markdown(job).split("\n") == [
        "**my＿pc＜＠1＞ 示例任务 跑完了 用时 不到 1 分钟**",
        "",
        "- 完成 经验本×1 纽本×3",
        "- 镜牢 1/1 用时 44 分",
        "- ＃ ［点我］(https：//a.cn) ＊＊x＊＊ ＜＠everyone＞ ｀c｀",
        "- － a",
        "- 1． b",
        "- －--",
        "- 进度 1.5 倍",
    ]
    assert result_markdown(replace(job, summary="")) == (
        "**my＿pc＜＠1＞ 示例任务 跑完了 用时 不到 1 分钟**"
    )


async def test_stale_result_is_not_pushed(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot())
    world.offset = timedelta(hours=25)
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert world.sent == []


async def test_waits_for_bot_then_flushes(db) -> None:
    job = await _finished(db)
    world = _World(db, None)
    assert await world.notifier.deliver(job) is store.NotifyState.PENDING
    assert await _state(db) is store.NotifyState.PENDING
    world.bot = _Bot()
    await world.notifier.flush("other-bot")
    assert world.sent == []
    await world.notifier.flush(ALICE.bot_id)
    assert len(world.sent) == 1
    assert await _state(db) is store.NotifyState.SENT


async def test_concurrent_delivery_sends_once(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot())
    await asyncio.gather(
        world.notifier.deliver(job), world.notifier.flush(ALICE.bot_id)
    )
    assert len(world.sent) == 1


async def test_unbound_device_is_not_notified(db) -> None:
    job = await _finished(db)
    await store.delete_device(db, ALICE, "台式机")
    world = _World(db, _Bot())
    assert await world.notifier.deliver(job) is store.NotifyState.NONE
    assert world.sent == []


async def test_bound_notice(db) -> None:
    device = await store.bind_device(db, ALICE, "台式机", hash_secret("t"))
    world = _World(db, _Bot())
    ticket = BindTicket(ALICE, "bind-msg", utc_now() + timedelta(minutes=10))
    await world.notifier.device_bound(device, ticket)
    ((_, text, msg_id, seq),) = world.sent
    assert text == "台式机 绑定好了 标识 openid 发 /pc 看看能用什么"
    assert (msg_id, seq) == ("bind-msg", 101)

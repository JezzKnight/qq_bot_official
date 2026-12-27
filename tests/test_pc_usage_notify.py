"""AI 任务用量在通知、Markdown、纯文本和 /pc 查询里保持一致。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

import pytest
from test_pc_notify import ALICE, _Bot, _bound, _finished, _refused, _World
from test_pc_service import _Link

from qq_bot.pc import pricing, store
from qq_bot.pc.notify import result_markdown, result_text
from qq_bot.pc.protocol import JobReport, JobState, JobUsage, UsageBucket
from qq_bot.pc.service import PcRequest, PcService
from qq_bot.platform.qqbot.reply import normalize_typing


def _usage(  # noqa: PLR0913
    *,
    coverage: Literal["complete", "partial", "unknown"],
    total: int,
    steps_seen: int,
    steps_counted: int,
    input_uncached: int | None = None,
    input_cached: int | None = None,
    output: int | None = None,
) -> JobUsage:
    buckets = []
    if steps_counted:
        buckets.append(
            UsageBucket(
                provider="deepseek",
                model="chat",
                hour_utc=None,
                input_uncached=input_uncached,
                input_cached=input_cached,
                output=output,
                total=total,
            )
        )
    return JobUsage(
        version=1,
        coverage=coverage,
        steps_seen=steps_seen,
        steps_counted=steps_counted,
        buckets=buckets,
    )


COMPLETE_USAGE = _usage(
    coverage="complete",
    total=2_047_356,
    steps_seen=2,
    steps_counted=2,
    input_uncached=64_907,
    input_cached=1_963_448,
    output=19_001,
)

PARTIAL_USAGE = _usage(
    coverage="partial",
    total=36_000,
    steps_seen=3,
    steps_counted=2,
    input_uncached=20_000,
    input_cached=8_000,
    output=8_000,
)

FAILED_USAGE = _usage(
    coverage="complete",
    total=17_200,
    steps_seen=1,
    steps_counted=1,
    input_uncached=12_000,
    input_cached=4_000,
    output=1_200,
)


async def _ai_job(  # noqa: PLR0913
    pool,
    *,
    state: JobState = JobState.SUCCEEDED,
    duration_ms: int | None = None,
    usage: JobUsage | None = None,
    cost: Decimal | None = None,
    result: str = "开头",
    unverified: bool = True,
    job_id: str = "j1",
) -> store.Job:
    binding = await _bound(pool, ALICE)
    await store.create_job(
        pool,
        store.NewJob(
            job_id,
            binding.device.id,
            binding.id,
            "ai",
            "AI 操作",
            "ask",
            {},
            "origin",
            is_ai=True,
        ),
    )
    report = JobReport(
        job_id=job_id,
        program="ai",
        action="ask",
        state=state,
        summary=result[:600],
        result=result,
        unverified=unverified,
        duration_ms=duration_ms,
        usage=usage,
        seq=1,
        started_at=0.0,
    )
    job = await store.apply_report(pool, binding.device.id, report)
    assert job is not None
    await pool.execute(
        "UPDATE pc_jobs SET estimated_cost_cny = $2 WHERE id = $1",
        job_id,
        cost,
    )
    saved = await store.get_job(pool, job_id)
    assert saved is not None
    return saved


async def _query(pool, job_id: str = "j1") -> str:
    service = PcService(pool, _Link())
    reply = await service.handle(PcRequest(ALICE, f"query-{job_id}", ""))
    return reply.text


@dataclass(frozen=True)
class _UsageCase:
    state: JobState
    duration_ms: int
    usage: JobUsage | None
    cost: Decimal | None
    core: str
    detail: str


@pytest.mark.parametrize(
    "case",
    [
        _UsageCase(
            JobState.SUCCEEDED,
            515_000,
            COMPLETE_USAGE,
            Decimal("0.18"),
            "耗时 8 分 35 秒 · 2,047,356 Token · 预估 ¥0.18",
            "输入 2,028,355，其中缓存命中 96.8% · 输出 19,001",
        ),
        _UsageCase(
            JobState.STOPPED,
            68_000,
            PARTIAL_USAGE,
            Decimal("0.03"),
            "耗时 1 分 08 秒 · 已记录 36,000 Token · 已记录部分预估 ¥0.03",
            "输入 28,000，其中缓存命中 28.6% · 输出 8,000",
        ),
        _UsageCase(
            JobState.FAILED,
            27_000,
            FAILED_USAGE,
            Decimal("0.02"),
            "耗时 27 秒 · 17,200 Token · 预估 ¥0.02",
            "输入 16,000，其中缓存命中 25.0% · 输出 1,200",
        ),
        _UsageCase(
            JobState.SUCCEEDED,
            124_000,
            COMPLETE_USAGE,
            None,
            "耗时 2 分 04 秒 · 2,047,356 Token · 费用暂无法估算",
            "输入 2,028,355，其中缓存命中 96.8% · 输出 19,001",
        ),
        _UsageCase(
            JobState.SUCCEEDED,
            12_000,
            None,
            None,
            "耗时 12 秒 · Token 未知 · 费用暂无法估算",
            "",
        ),
    ],
)
async def test_usage_display_is_consistent_everywhere(db, case: _UsageCase) -> None:
    job = await _ai_job(
        db,
        state=case.state,
        duration_ms=case.duration_ms,
        usage=case.usage,
        cost=case.cost,
    )
    core = case.core
    detail = case.detail
    markdown = result_markdown(job)
    plain = result_text(job)
    assert core in markdown
    assert core in plain
    assert detail in markdown
    assert detail in plain
    world = _World(db, _Bot())
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    sent_markdown = world.sent[0][1]
    assert core in sent_markdown
    assert detail in sent_markdown
    assert world.types == ["markdown"]
    await store.set_notify_state(db, job.id, store.NotifyState.PENDING)
    world.bot = _Bot(_refused(40000))
    world.sent.clear()
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert world.types == ["markdown", "text"]
    sent_text = world.sent[1][1]
    assert core in sent_text
    assert normalize_typing(detail) in sent_text
    query = await _query(db)
    assert core in query
    assert detail in query
    assert job.title in markdown


async def test_failed_job_keeps_usage_and_state(db) -> None:
    job = await _ai_job(
        db,
        state=JobState.FAILED,
        duration_ms=27_000,
        usage=FAILED_USAGE,
        cost=Decimal("0.02"),
        unverified=True,
    )
    text = result_text(job)
    assert "没跑完" in text
    assert "耗时 27 秒 · 17,200 Token · 预估 ¥0.02" in text
    markdown = result_markdown(job)
    assert "**台式机 AI 操作 没跑完**" in markdown
    query = await _query(db)
    assert "上次 AI 操作 没跑完" in query
    assert "耗时 27 秒 · 17,200 Token · 预估 ¥0.02" in query


async def test_unknown_usage_is_not_zero(db) -> None:
    job = await _ai_job(
        db,
        state=JobState.SUCCEEDED,
        duration_ms=12_000,
        usage=_usage(
            coverage="unknown",
            total=0,
            steps_seen=2,
            steps_counted=0,
        ),
        cost=None,
    )
    stats = "耗时 12 秒 · Token 未知 · 费用暂无法估算"
    assert stats in result_text(job)
    assert stats in result_markdown(job)
    assert "0 Token" not in result_text(job)
    assert stats in await _query(db)


async def test_long_reply_fits_segments_and_keeps_stats_once(db) -> None:
    result = "\n".join(["甲" * 900, "乙" * 900, "丙" * 900, "丁" * 300])
    job = await _ai_job(
        db,
        duration_ms=515_000,
        usage=COMPLETE_USAGE,
        cost=Decimal("0.18"),
        result=result,
    )
    world = _World(db, _Bot())
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert 1 < len(world.sent) <= 3
    core = "耗时 8 分 35 秒 · 2,047,356 Token · 预估 ¥0.18"
    assert core in world.sent[0][1]
    assert sum(core in item[1] for item in world.sent) == 1
    assert all(len(item[1]) <= 1000 for item in world.sent)
    assert "结果未核实" in world.sent[0][1]
    assert world.sent[0][1].rstrip().splitlines()[0].endswith("**")
    for item in world.sent[1:]:
        assert core not in item[1]


async def test_ordinary_job_has_no_usage_stats(db) -> None:
    job = await _finished(db)
    assert result_text(job) == ("台式机 示例任务 跑完了 用时 不到 1 分钟\n做了三件事")
    markdown = result_markdown(job)
    assert "Token" not in markdown
    assert "耗时" not in markdown
    world = _World(db, _Bot())
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert "Token" not in world.sent[0][1]
    query = await _query(db)
    assert "上次 示例任务 完成" in query
    assert "Token" not in query
    assert "耗时" not in query


def _ai_report(*, state: JobState, seq: int, usage: JobUsage | None) -> JobReport:
    return JobReport(
        job_id="j1",
        program="ai",
        action="ask",
        state=state,
        summary="完成",
        result="完成",
        unverified=False,
        duration_ms=12_000,
        usage=usage,
        seq=seq,
        started_at=0.0,
    )


async def test_real_quote_persists_to_reply_and_notify(db) -> None:
    binding = await _bound(db, ALICE)
    await store.create_job(
        db,
        store.NewJob(
            "j1",
            binding.device.id,
            binding.id,
            "ai",
            "AI 操作",
            "ask",
            {},
            "origin",
            is_ai=True,
        ),
    )
    usage = JobUsage(
        version=1,
        coverage="complete",
        steps_seen=1,
        steps_counted=1,
        buckets=[
            UsageBucket(
                provider="deepseek-official",
                model="deepseek-flash",
                hour_utc="2026-12-27T03:00:00Z",
                input_uncached=6_000,
                input_cached=1_000_000,
                cache_write=0,
                output=1_000,
                total=1_007_000,
            )
        ],
    )
    running = _ai_report(state=JobState.RUNNING, seq=1, usage=None)
    assert await store.apply_report(db, binding.device.id, running) is not None
    assert await store.apply_report(db, binding.device.id, running) is None
    terminal = _ai_report(state=JobState.SUCCEEDED, seq=2, usage=usage)
    job = await store.apply_report(db, binding.device.id, terminal)
    assert job is not None
    assert await store.apply_report(db, binding.device.id, terminal) is None
    quote = pricing.quote_usage(usage)
    assert quote.amount_cny == Decimal("0.03")
    saved = await store.get_job(db, "j1")
    assert saved is not None
    assert saved.usage == usage
    assert saved.estimated_cost_cny == quote.amount_cny
    assert saved.pricing_snapshot == quote.snapshot
    expected = "耗时 12 秒 · 1,007,000 Token · 预估 ¥0.03"
    detail = "输入 1,006,000，其中缓存命中 99.4% · 输出 1,000"
    world = _World(db, _Bot())
    assert await world.notifier.deliver(saved) is store.NotifyState.SENT
    sent = world.sent[0][1]
    query = await _query(db)
    assert expected in sent
    assert expected in query
    assert detail in sent
    assert detail in query

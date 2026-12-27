"""JobReport 耗时与用量扩展的协议测试。"""

import pytest
from pydantic import ValidationError

from qq_bot.pc.protocol import JobReport, JobUpdate, parse_client_message


def _job(**extra: object) -> JobReport:
    data: dict[str, object] = {
        "job_id": "job-1",
        "program": "browser",
        "action": "open",
        "state": "succeeded",
        "seq": 3,
        "started_at": 1.0,
        "result": "最终结果",
    }
    data.update(extra)
    return JobReport.model_validate(data)


def _bucket(**extra: object) -> dict[str, object]:
    bucket: dict[str, object] = {
        "provider": "deepseek-official",
        "model": "deepseek-flash",
        "hour_utc": "2026-12-27T03:00:00Z",
        "input_uncached": 10,
        "input_cached": 0,
        "cache_write": 0,
        "output": 5,
        "total": 15,
    }
    bucket.update(extra)
    return bucket


def _usage(**extra: object) -> dict[str, object]:
    usage: dict[str, object] = {
        "version": 1,
        "coverage": "complete",
        "steps_seen": 1,
        "steps_counted": 1,
        "buckets": [_bucket()],
    }
    usage.update(extra)
    return usage


def _usage_with_bucket(**extra: object) -> dict[str, object]:
    return _usage(buckets=[_bucket(**extra)])


def test_old_report_and_update_roundtrip():
    parsed = parse_client_message(
        '{"type":"job_update","job":{"job_id":"job-1","program":"browser",'
        '"action":"open","state":"succeeded","seq":4,"started_at":1.0,'
        '"result":"最终结果"}}'
    )
    assert isinstance(parsed, JobUpdate)
    update = parsed
    assert update.job.duration_ms is None
    assert update.job.usage is None
    restored = JobUpdate.model_validate_json(update.model_dump_json()).job
    assert restored.state.value == "succeeded"
    assert restored.result == "最终结果"
    assert restored.seq == 4
    assert restored.duration_ms is None
    assert restored.usage is None


def test_valid_sample_roundtrip():
    bucket = {
        "provider": "deepseek-official",
        "model": "deepseek-flash",
        "hour_utc": "2026-12-27T03:00:00Z",
        "input_uncached": 64835,
        "input_cached": 1963520,
        "cache_write": 0,
        "output": 19001,
        "total": 2047356,
    }
    usage = {
        "version": 1,
        "coverage": "complete",
        "steps_seen": 47,
        "steps_counted": 47,
        "buckets": [bucket],
    }
    job = _job(duration_ms=514797, usage=usage, result="处理完成")
    direct = JobReport.model_validate_json(job.model_dump_json())
    assert direct.duration_ms == 514797
    assert direct.usage is not None

    update = JobUpdate(job=job)
    restored = JobUpdate.model_validate_json(update.model_dump_json()).job
    assert restored.state.value == "succeeded"
    assert restored.result == "处理完成"
    assert restored.duration_ms == 514797
    assert restored.usage is not None
    assert restored.usage.version == 1
    assert restored.usage.steps_counted == 47
    saved = restored.usage.buckets[0]
    assert saved.provider == "deepseek-official"
    assert saved.model == "deepseek-flash"
    assert saved.hour_utc == "2026-12-27T03:00:00Z"
    assert saved.input_uncached == 64835
    assert saved.input_cached == 1963520
    assert saved.cache_write == 0
    assert saved.output == 19001
    assert saved.total == 2047356


def test_partial_and_zero_usage():
    bucket = {
        "provider": "",
        "model": "",
        "hour_utc": None,
        "input_uncached": 7,
        "total": 20,
    }
    partial = _usage(
        coverage="partial",
        steps_seen=5,
        steps_counted=1,
        buckets=[bucket],
    )
    job = _job(usage=partial)
    assert job.usage is not None
    assert job.usage.steps_seen == 5
    assert job.usage.steps_counted == 1
    saved = job.usage.buckets[0]
    assert saved.input_uncached == 7
    assert saved.input_cached is None
    assert saved.cache_write is None
    assert saved.output is None
    assert saved.total == 20

    unknown = _usage(coverage="unknown", steps_seen=9, steps_counted=0, buckets=[])
    assert _job(usage=unknown).usage is not None

    zero_job = _job(usage=_usage(steps_seen=0, steps_counted=0, buckets=[]))
    assert zero_job.usage is not None
    assert zero_job.usage.buckets == []

    max_bucket = _bucket(
        input_uncached=None,
        input_cached=None,
        cache_write=None,
        output=None,
        total=2**63 - 1,
    )
    max_job = _job(usage=_usage(buckets=[max_bucket]))
    assert max_job.usage is not None
    assert max_job.usage.buckets[0].total == 2**63 - 1


@pytest.mark.parametrize("bad_duration", [-1, True, 1.5, "1", 86_400_001])
def test_invalid_duration_only_degrades_itself(bad_duration: object):
    job = _job(duration_ms=bad_duration, usage=_usage())
    assert job.duration_ms is None
    assert job.usage is not None
    assert job.state.value == "succeeded"
    assert job.result == "最终结果"


def test_duration_boundaries():
    assert _job(duration_ms=0).duration_ms == 0
    assert _job(duration_ms=86_400_000).duration_ms == 86_400_000


def test_invalid_extensions_keep_terminal_job():
    update = JobUpdate.model_validate(
        {
            "type": "job_update",
            "job": {
                "job_id": "job-9",
                "program": "browser",
                "action": "open",
                "state": "failed",
                "seq": 7,
                "started_at": 1.0,
                "result": "失败原因",
                "duration_ms": -5,
                "usage": {"version": 2},
            },
        }
    )
    assert update.job.state.value == "failed"
    assert update.job.result == "失败原因"
    assert update.job.seq == 7
    assert update.job.duration_ms is None
    assert update.job.usage is None


@pytest.mark.parametrize(
    "bad_usage",
    [
        _usage(version=2),
        _usage(version=True),
        _usage(version=1.0),
        _usage(version="1"),
        _usage(coverage="maybe"),
        _usage(steps_seen=-1),
        _usage(steps_seen=True),
        _usage(steps_seen=2**31),
        _usage(steps_counted=0),
        _usage(coverage="partial", steps_seen=2, steps_counted=3),
        _usage(price=1),
        _usage(coverage="unknown", steps_seen=3, steps_counted=1, buckets=[]),
        _usage(
            coverage="unknown",
            steps_seen=3,
            steps_counted=0,
            buckets=[_bucket()],
        ),
        _usage(steps_seen=0, steps_counted=0, buckets=[_bucket()]),
        _usage(coverage="partial", steps_seen=2, steps_counted=2, buckets=[]),
        _usage(
            coverage="partial",
            steps_seen=10,
            steps_counted=1,
            buckets=[_bucket(), _bucket(provider="other")],
        ),
        _usage(
            steps_seen=9,
            steps_counted=9,
            buckets=[_bucket(provider=f"p{index}") for index in range(9)],
        ),
    ],
)
def test_invalid_usage_values_degrade(bad_usage: object):
    job = _job(usage=bad_usage, duration_ms=100)
    assert job.usage is None
    assert job.duration_ms == 100
    assert job.state.value == "succeeded"
    assert job.result == "最终结果"


@pytest.mark.parametrize(
    "bad_usage",
    [
        _usage_with_bucket(provider="a" * 65),
        _usage_with_bucket(provider="bad provider"),
        _usage_with_bucket(model="模型"),
        _usage_with_bucket(hour_utc="2026-02-30T03:00:00Z"),
        _usage_with_bucket(hour_utc="2026-12-27T03:30:00Z"),
        _usage_with_bucket(hour_utc="2026-12-27T03:00:00+00:00"),
        _usage_with_bucket(hour_utc="2026-12-27 03:00:00Z"),
        _usage_with_bucket(hour_utc="2026-12-27T1\u0663:00:00Z"),
        _usage_with_bucket(hour_utc=123),
        _usage_with_bucket(total=-1),
        _usage_with_bucket(total=True),
        _usage_with_bucket(total=1.5),
        _usage_with_bucket(total="15"),
        _usage_with_bucket(input_uncached=-1),
        _usage_with_bucket(input_cached=True),
        _usage_with_bucket(cache_write="0"),
        _usage_with_bucket(output=1.0),
        _usage_with_bucket(total=2**63),
        _usage_with_bucket(input_uncached=2**63, total=2**63),
        # 已知拆分之和大于总量
        _usage_with_bucket(
            input_uncached=11,
            input_cached=None,
            cache_write=None,
            output=None,
            total=10,
        ),
        # 拆分齐全但之和小于总量
        _usage_with_bucket(total=16),
        # 必填字段缺失
        _usage(buckets=[{"model": "m", "hour_utc": None, "total": 0}]),
        _usage(buckets=[{"provider": "p", "hour_utc": None, "total": 0}]),
        _usage(buckets=[{"provider": "p", "model": "m", "total": 0}]),
        _usage(buckets=[{"provider": "p", "model": "m", "hour_utc": None}]),
        # 桶内禁止未知字段
        _usage_with_bucket(price=1),
    ],
)
def test_invalid_bucket_degrades_usage(bad_usage: object):
    job = _job(usage=bad_usage)
    assert job.usage is None
    assert job.state.value == "succeeded"
    assert job.result == "最终结果"


@pytest.mark.parametrize(
    "bad_usage",
    [
        _usage(
            coverage="partial",
            steps_seen=5,
            steps_counted=2,
            buckets=[_bucket(), _bucket()],
        ),
        _usage(
            coverage="partial",
            steps_seen=5,
            steps_counted=2,
            buckets=[_bucket(hour_utc=None), _bucket(hour_utc=None)],
        ),
        # 所有桶总量合计超出 2**63 - 1
        _usage(
            coverage="partial",
            steps_seen=2,
            steps_counted=2,
            buckets=[
                _bucket(
                    provider="p1",
                    input_uncached=None,
                    input_cached=None,
                    cache_write=None,
                    output=None,
                    total=2**63 - 1,
                ),
                _bucket(
                    provider="p2",
                    input_uncached=None,
                    input_cached=None,
                    cache_write=None,
                    output=None,
                    total=2**63 - 1,
                ),
            ],
        ),
    ],
)
def test_duplicate_and_overflow_buckets_degrade(bad_usage: object):
    job = _job(usage=bad_usage)
    assert job.usage is None
    assert job.state.value == "succeeded"


def test_seq_constraints_preserved():
    with pytest.raises(ValidationError):
        _job(seq=0)
    with pytest.raises(ValidationError):
        _job(seq=2**31)
    with pytest.raises(ValidationError):
        _job(seq=0, duration_ms=-1)
    assert _job(seq=2**31 - 1).seq == 2**31 - 1

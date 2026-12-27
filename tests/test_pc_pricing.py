"""服务端用量估价的离线测试。"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Literal

from qq_bot.pc.pricing import PRICE_VERSION, quote_usage
from qq_bot.pc.protocol import JobUsage, UsageBucket

_PROVIDER = "deepseek-official"
_MODEL = "deepseek-flash"
_REPLAY_COUNTS: dict[str, int] = {
    "input_uncached": 64_835,
    "input_cached": 1_963_520,
    "cache_write": 0,
    "output": 19_001,
    "total": 2_047_356,
}


def _bucket(
    hour_utc: str | None = "2026-12-27T03:00:00Z",
    **overrides: object,
) -> UsageBucket:
    fields: dict[str, object] = {
        "provider": _PROVIDER,
        "model": _MODEL,
        "hour_utc": hour_utc,
        **_REPLAY_COUNTS,
    }
    fields.update(overrides)
    return UsageBucket(**fields)  # type: ignore[arg-type]


def _usage(
    buckets: list[UsageBucket],
    coverage: Literal["complete", "partial", "unknown"] = "complete",
    steps_seen: int = 1,
    steps_counted: int = 1,
) -> JobUsage:
    return JobUsage(
        version=1,
        coverage=coverage,
        steps_seen=steps_seen,
        steps_counted=steps_counted,
        buckets=buckets,
    )


def test_replay_idle_amount_matches_baseline() -> None:
    quote = quote_usage(_usage([_bucket()]))
    assert quote.amount_cny == Decimal("0.1801094")
    assert quote.snapshot["status"] == "complete"
    assert quote.snapshot["version"] == PRICE_VERSION
    assert quote.snapshot["reasons"] == []
    buckets = quote.snapshot["buckets"]
    assert isinstance(buckets, list)
    assert buckets[0]["period"] == "idle"
    assert buckets[0]["unit_prices"] == {
        "input_cached": "0.02",
        "input_uncached": "1",
        "output": "4",
    }
    json.dumps(quote.snapshot)


def test_replay_peak_amount_matches_baseline() -> None:
    # 2026-12-28 周一 03:00Z = 北京时间 11:00，处于高峰段
    quote = quote_usage(_usage([_bucket("2026-12-28T03:00:00Z")]))
    assert quote.amount_cny == Decimal("0.3602188")
    assert quote.snapshot["status"] == "complete"
    buckets = quote.snapshot["buckets"]
    assert isinstance(buckets, list)
    assert buckets[0]["period"] == "peak"
    assert buckets[0]["unit_prices"] == {
        "input_cached": "0.04",
        "input_uncached": "2",
        "output": "8",
    }


def test_peak_window_boundaries_are_half_open() -> None:
    cases = {
        "2026-12-28T01:00:00Z": "peak",  # 09:00 左闭
        "2026-12-28T04:00:00Z": "idle",  # 12:00 左开
        "2026-12-28T06:00:00Z": "peak",  # 14:00 左闭
        "2026-12-28T10:00:00Z": "idle",  # 18:00 左开
    }
    for hour_utc, period in cases.items():
        quote = quote_usage(_usage([_bucket(hour_utc)]))
        assert quote.amount_cny is not None
        buckets = quote.snapshot["buckets"]
        assert isinstance(buckets, list)
        assert buckets[0]["period"] == period


def test_utc_to_beijing_day_rollover() -> None:
    # 周一 16:00Z 已是北京时间周二 00:00，空闲
    quote = quote_usage(_usage([_bucket("2026-12-28T16:00:00Z")]))
    assert quote.amount_cny == Decimal("0.1801094")
    buckets = quote.snapshot["buckets"]
    assert isinstance(buckets, list)
    assert buckets[0]["period"] == "idle"


def test_weekend_and_confirmed_holiday_calendar_are_idle() -> None:
    # 2026-12-27 周日 11:00 仍按空闲
    sunday = quote_usage(_usage([_bucket("2026-12-27T03:00:00Z")]))
    assert sunday.amount_cny == Decimal("0.1801094")
    # 2027-01-02 周六可报价，工作日非高峰也可报价
    saturday = quote_usage(_usage([_bucket("2027-01-02T03:00:00Z")]))
    assert saturday.amount_cny == Decimal("0.1801094")
    off_peak = quote_usage(_usage([_bucket("2027-01-01T00:00:00Z")]))
    assert off_peak.amount_cny == Decimal("0.1801094")


def test_unconfirmed_2027_weekday_peak_is_unknown() -> None:
    quote = quote_usage(_usage([_bucket("2027-01-01T03:00:00Z")]))
    assert quote.amount_cny is None
    assert quote.snapshot["status"] == "unknown"
    assert quote.snapshot["reasons"] == ["calendar_unconfirmed"]


def test_before_effective_date_is_unknown() -> None:
    quote = quote_usage(_usage([_bucket("2026-12-26T03:00:00Z")]))
    assert quote.amount_cny is None
    assert quote.snapshot["reasons"] == ["rate_not_effective"]


def test_missing_hour_and_route_are_unknown() -> None:
    no_hour = quote_usage(_usage([_bucket(None)]))
    assert no_hour.amount_cny is None
    assert no_hour.snapshot["reasons"] == ["hour_missing"]

    other_model = quote_usage(_usage([_bucket(model="deepseek-chat")]))
    assert other_model.amount_cny is None
    assert other_model.snapshot["reasons"] == ["route_unknown"]

    other_provider = quote_usage(_usage([_bucket(provider="third-party")]))
    assert other_provider.amount_cny is None
    assert other_provider.snapshot["reasons"] == ["route_unknown"]


def test_missing_split_or_unknown_write_is_unknown() -> None:
    no_split = _bucket(input_uncached=None, input_cached=None, output=None)
    no_split_quote = quote_usage(_usage([no_split]))
    assert no_split_quote.amount_cny is None
    assert no_split_quote.snapshot["reasons"] == ["splits_missing"]

    unknown_write = _bucket(cache_write=None)
    unknown_write_quote = quote_usage(_usage([unknown_write]))
    assert unknown_write_quote.amount_cny is None
    assert unknown_write_quote.snapshot["reasons"] == ["cache_write_unpriced"]

    nonzero_write = quote_usage(
        _usage(
            [
                _bucket(
                    input_uncached=0,
                    input_cached=0,
                    cache_write=10,
                    output=0,
                    total=10,
                )
            ]
        )
    )
    assert nonzero_write.amount_cny is None
    assert nonzero_write.snapshot["reasons"] == ["cache_write_unpriced"]


def test_unknown_and_uncounted_partial_are_not_zero() -> None:
    no_usage = quote_usage(None)
    assert no_usage.amount_cny is None
    assert no_usage.snapshot["status"] == "unknown"
    assert no_usage.snapshot["reasons"] == ["no_usage"]

    unknown = quote_usage(_usage([], coverage="unknown", steps_seen=3, steps_counted=0))
    assert unknown.amount_cny is None
    assert unknown.snapshot["status"] == "unknown"
    assert unknown.snapshot["reasons"] == ["usage_unknown"]

    uncounted = quote_usage(
        _usage([], coverage="partial", steps_seen=3, steps_counted=0)
    )
    assert uncounted.amount_cny is None
    assert uncounted.snapshot["status"] == "unknown"
    assert uncounted.snapshot["reasons"] == ["no_counted_usage"]


def test_partial_with_trusted_buckets_reports_known_part() -> None:
    quote = quote_usage(
        _usage(
            [_bucket("2026-12-27T03:00:00Z")],
            coverage="partial",
            steps_seen=5,
            steps_counted=2,
        )
    )
    assert quote.amount_cny == Decimal("0.1801094")
    assert quote.snapshot["status"] == "partial"
    assert quote.snapshot["reasons"] == []


def test_partial_with_unpriceable_bucket_is_unknown() -> None:
    quote = quote_usage(
        _usage(
            [
                _bucket("2026-12-27T03:00:00Z"),
                _bucket("2027-01-01T03:00:00Z"),
            ],
            coverage="partial",
            steps_seen=5,
            steps_counted=2,
        )
    )
    assert quote.amount_cny is None
    assert quote.snapshot["status"] == "unknown"
    assert quote.snapshot["reasons"] == ["calendar_unconfirmed"]


def test_complete_zero_calls_reports_zero() -> None:
    quote = quote_usage(_usage([], coverage="complete", steps_seen=0, steps_counted=0))
    assert quote.amount_cny == Decimal(0)
    assert quote.snapshot["status"] == "complete"
    assert quote.snapshot["reasons"] == []
    assert quote.snapshot["amount_cny"] == "0"
    json.dumps(quote.snapshot)


def test_snapshot_does_not_attach_raw_input() -> None:
    quote = quote_usage(_usage([_bucket()]))
    serialized = json.dumps(quote.snapshot)
    assert "64835" not in serialized
    assert "1963520" not in serialized
    assert _PROVIDER not in serialized
    assert _MODEL not in serialized
    assert "2026-12-27T03:00:00Z" not in serialized

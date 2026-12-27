"""按已核对的官方价目表估算任务用量费用。

离线纯函数，不访问网络；未知或无法拆分的用量一律不猜测。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .protocol import JobUsage, UsageBucket

# 价格表版本随费率或节假日日历调整递增
PRICE_VERSION = "2026-12-27-v1"
SUPPORTED_USAGE_VERSION = 1
_PER_MILLION = Decimal(1_000_000)
_BEIJING = timezone(timedelta(hours=8))
_WEEKEND_START = 5

REASON_NO_USAGE = "no_usage"
REASON_USAGE_UNKNOWN = "usage_unknown"
REASON_USAGE_VERSION = "usage_version"
REASON_NO_COUNTED_USAGE = "no_counted_usage"
REASON_NO_BUCKETS = "no_buckets"
REASON_ROUTE_UNKNOWN = "route_unknown"
REASON_HOUR_MISSING = "hour_missing"
REASON_HOUR_INVALID = "hour_invalid"
REASON_RATE_NOT_EFFECTIVE = "rate_not_effective"
REASON_CALENDAR_UNCONFIRMED = "calendar_unconfirmed"
REASON_SPLITS_MISSING = "splits_missing"
REASON_CACHE_WRITE_UNPRICED = "cache_write_unpriced"


@dataclass(frozen=True)
class _Prices:
    """每百万 Token 的人民币单价。"""

    input_cached: Decimal
    input_uncached: Decimal
    output: Decimal


@dataclass(frozen=True)
class _PricePlan:
    version: str
    provider: str
    model: str
    effective_from: date
    calendar_confirmed_through: date
    holidays: frozenset[date]
    peak_windows: tuple[tuple[time, time], ...]
    idle_prices: _Prices
    peak_prices: _Prices


# 只有核对过该路由与日历的时段才可报价；2027 年起工作日高峰暂缺
_PRICE_PLAN = _PricePlan(
    version=PRICE_VERSION,
    provider="deepseek-official",
    model="deepseek-flash",
    effective_from=date(2026, 12, 27),
    calendar_confirmed_through=date(2026, 12, 31),
    holidays=frozenset(),
    peak_windows=((time(9), time(12)), (time(14), time(18))),
    idle_prices=_Prices(
        input_cached=Decimal("0.02"),
        input_uncached=Decimal(1),
        output=Decimal(4),
    ),
    peak_prices=_Prices(
        input_cached=Decimal("0.04"),
        input_uncached=Decimal(2),
        output=Decimal(8),
    ),
)


@dataclass(frozen=True)
class Quote:
    """一次估价的金额与可序列化明细。"""

    amount_cny: Decimal | None
    snapshot: dict[str, object]


@dataclass(frozen=True)
class _BucketResult:
    period: str | None
    prices: _Prices | None
    amount_cny: Decimal | None
    reason: str | None


def _prices_snapshot(prices: _Prices) -> dict[str, str]:
    return {
        "input_cached": str(prices.input_cached),
        "input_uncached": str(prices.input_uncached),
        "output": str(prices.output),
    }


def _bucket_snapshot(result: _BucketResult) -> dict[str, object]:
    prices = None if result.prices is None else _prices_snapshot(result.prices)
    amount = None if result.amount_cny is None else str(result.amount_cny)
    return {
        "period": result.period,
        "unit_prices": prices,
        "amount_cny": amount,
        "reason": result.reason,
    }


def _make_snapshot(
    status: str,
    amount: Decimal | None,
    reasons: list[str],
    buckets: list[_BucketResult],
) -> dict[str, object]:
    return {
        "version": _PRICE_PLAN.version,
        "status": status,
        "currency": "CNY",
        "amount_cny": None if amount is None else str(amount),
        "reasons": reasons,
        "buckets": [_bucket_snapshot(result) for result in buckets],
    }


def _unknown_quote(reason: str) -> Quote:
    return Quote(
        amount_cny=None,
        snapshot=_make_snapshot("unknown", None, [reason], []),
    )


def _parse_beijing_hour(hour_utc: str) -> datetime:
    # 带时区解析后交给 astimezone，跨日换算不会让小时溢出
    parsed = datetime.strptime(hour_utc, "%Y-%m-%dT%H:00:00%z")
    return parsed.astimezone(_BEIJING)


def _in_peak(local_time: time) -> bool:
    return any(start <= local_time < end for start, end in _PRICE_PLAN.peak_windows)


def _calendar_period(local: datetime) -> tuple[str | None, str | None]:
    local_date = local.date()
    if local_date.weekday() >= _WEEKEND_START or local_date in _PRICE_PLAN.holidays:
        return "idle", None
    if _in_peak(local.time()):
        if local_date > _PRICE_PLAN.calendar_confirmed_through:
            return None, REASON_CALENDAR_UNCONFIRMED
        return "peak", None
    return "idle", None


def _classify_period(hour_utc: str | None) -> tuple[str | None, str | None]:
    if hour_utc is None:
        return None, REASON_HOUR_MISSING
    try:
        local = _parse_beijing_hour(hour_utc)
    except ValueError:
        return None, REASON_HOUR_INVALID
    if local.date() < _PRICE_PLAN.effective_from:
        return None, REASON_RATE_NOT_EFFECTIVE
    return _calendar_period(local)


def _prices_for(period: str) -> _Prices:
    if period == "peak":
        return _PRICE_PLAN.peak_prices
    return _PRICE_PLAN.idle_prices


def _price_bucket(bucket: UsageBucket) -> _BucketResult:
    if bucket.provider != _PRICE_PLAN.provider or bucket.model != _PRICE_PLAN.model:
        return _BucketResult(None, None, None, REASON_ROUTE_UNKNOWN)
    period, reason = _classify_period(bucket.hour_utc)
    if period is None:
        return _BucketResult(None, None, None, reason)
    if (
        bucket.input_uncached is None
        or bucket.input_cached is None
        or bucket.output is None
    ):
        return _BucketResult(period, None, None, REASON_SPLITS_MISSING)
    if bucket.cache_write is None or bucket.cache_write != 0:
        return _BucketResult(period, None, None, REASON_CACHE_WRITE_UNPRICED)
    prices = _prices_for(period)
    amount = (
        Decimal(bucket.input_uncached) * prices.input_uncached
        + Decimal(bucket.input_cached) * prices.input_cached
        + Decimal(bucket.output) * prices.output
    ) / _PER_MILLION
    return _BucketResult(period, prices, amount, None)


def _unique_reasons(results: list[_BucketResult]) -> list[str]:
    reasons: list[str] = []
    for result in results:
        if result.reason is not None and result.reason not in reasons:
            reasons.append(result.reason)
    return reasons


def _validate_usage(usage: JobUsage) -> Quote | None:
    if usage.version != SUPPORTED_USAGE_VERSION:
        return _unknown_quote(REASON_USAGE_VERSION)
    if usage.coverage == "unknown":
        return _unknown_quote(REASON_USAGE_UNKNOWN)
    return None


def _zero_usage_quote(usage: JobUsage) -> Quote:
    if usage.coverage == "complete":
        amount = Decimal(0)
        return Quote(amount, _make_snapshot("complete", amount, [], []))
    return _unknown_quote(REASON_NO_COUNTED_USAGE)


def _price_usage(usage: JobUsage) -> Quote:
    results = [_price_bucket(bucket) for bucket in usage.buckets]
    total = Decimal(0)
    failed = False
    for result in results:
        if result.amount_cny is None:
            failed = True
            continue
        total += result.amount_cny
    if failed:
        return Quote(
            amount_cny=None,
            snapshot=_make_snapshot("unknown", None, _unique_reasons(results), results),
        )
    status = "partial" if usage.coverage == "partial" else "complete"
    return Quote(
        amount_cny=total,
        snapshot=_make_snapshot(status, total, [], results),
    )


def quote_usage(usage: JobUsage | None) -> Quote:
    """根据任务用量给出费用；无法完整定价的桶令整份结果未知。"""
    if usage is None:
        return _unknown_quote(REASON_NO_USAGE)
    invalid = _validate_usage(usage)
    if invalid is not None:
        return invalid
    if usage.steps_counted == 0:
        return _zero_usage_quote(usage)
    if not usage.buckets:
        return _unknown_quote(REASON_NO_BUCKETS)
    return _price_usage(usage)

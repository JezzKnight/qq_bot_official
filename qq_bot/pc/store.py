"""设备、绑定与任务的 PostgreSQL 读写。

归属只由 ``Binding`` 决定，而 ``Binding`` 只能按完整的 ``Identity``
（指令）或已鉴权连接的设备号（会话）查出。
传入的连接池要注册 jsonb codec（与 ``PgRepository`` 一致）。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

import asyncpg

from qq_bot.pc import pricing
from qq_bot.pc.binding import Identity
from qq_bot.pc.protocol import (
    MAX_BINDINGS,
    ActionParams,
    JobReport,
    JobState,
    JobUsage,
)

if TYPE_CHECKING:
    from datetime import datetime, timedelta
    from decimal import Decimal

# 每个身份的电脑上限
MAX_DEVICES = 5
# 库里没有任何绑定的设备上限（登记是匿名的）
MAX_UNBOUND_DEVICES = 500
# 刚下发的任务可能还没进客户端的记录，对账时先放过
LOST_GRACE_SECONDS = 30

logger = logging.getLogger(__name__)

_SERVER_STATES = frozenset({JobState.PENDING, JobState.REJECTED, JobState.LOST})

_DEVICE_COLUMNS = "id, name, last_seen_at"
_BINDING_SELECT = """
    SELECT b.id AS binding_id, b.bot_id, b.group_openid, b.openid,
           b.created_at AS bound_at, d.id, d.name, d.last_seen_at
      FROM pc_bindings b JOIN pc_devices d ON d.id = b.device_id
"""
_JOB_SELECT = """
    SELECT j.id, j.device_id, d.name AS device_name, j.binding_id,
           b.bot_id, b.group_openid, b.openid,
           j.program, j.title, j.action, j.params, j.state, j.detail, j.summary,
           j.origin_msg_id, j.created_at, j.updated_at, j.finished_at,
           j.notify_state, j.result, j.unverified, j.reply_msg_id, j.reply_at,
           j.is_ai, j.duration_ms, j.usage, j.estimated_cost_cny,
           j.pricing_snapshot
"""
_JOB_JOIN = """
    JOIN pc_devices d ON d.id = j.device_id
    JOIN pc_bindings b ON b.id = j.binding_id
"""


class NotifyState(str, Enum):
    NONE = "none"
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


class BindRefusal(Enum):
    """为什么不能把这台电脑绑给这个身份。"""

    DEVICE_LIMIT = "device_limit"  # 身份名下的电脑满了
    BINDING_LIMIT = "binding_limit"  # 这台电脑的绑定满了
    SAME_NAME = "same_name"  # 身份名下已有同名的另一台
    ALREADY_BOUND = "already_bound"


class JobCreation(Enum):
    CREATED = "created"
    DUPLICATE = "duplicate"  # 同一消息重复到达
    REVOKED = "revoked"  # 绑定已经不在，没有写入


class DeviceGoneError(Exception):
    """要绑定的设备记录已经不在。"""


@dataclass(frozen=True)
class Device:
    id: int
    name: str
    last_seen_at: datetime | None


@dataclass(frozen=True)
class Binding:
    id: int
    device: Device
    identity: Identity
    bound_at: datetime


@dataclass(frozen=True)
class NewJob:
    id: str
    device_id: int
    binding_id: int
    program: str
    title: str
    action: str
    params: ActionParams
    origin_msg_id: str
    is_ai: bool = False


@dataclass(frozen=True)
class Job:
    id: str
    device_id: int
    device_name: str
    binding_id: int
    identity: Identity
    program: str
    title: str
    action: str
    params: ActionParams
    state: JobState
    detail: str
    summary: str
    origin_msg_id: str
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None
    notify_state: NotifyState
    result: str
    unverified: bool
    # 发起人最近一次有效回答的消息，空串表示还没有，回复时用 origin_msg_id
    reply_msg_id: str
    reply_at: datetime | None
    is_ai: bool = False
    duration_ms: int | None = None
    usage: JobUsage | None = None
    estimated_cost_cny: Decimal | None = None
    pricing_snapshot: dict[str, object] | None = None


def job_id_for(bot_id: str, message_id: str) -> str:
    """任务号由 QQ 消息推出，同一条消息重复到达得到同一个号。"""
    return hashlib.sha256(f"{bot_id}:{message_id}".encode()).hexdigest()[:16]


def _device(row: asyncpg.Record) -> Device:
    return Device(id=row["id"], name=row["name"], last_seen_at=row["last_seen_at"])


def _identity(row: asyncpg.Record) -> Identity:
    return Identity(row["bot_id"], row["group_openid"], row["openid"])


def _binding(row: asyncpg.Record) -> Binding:
    return Binding(
        id=row["binding_id"],
        device=_device(row),
        identity=_identity(row),
        bound_at=row["bound_at"],
    )


def _decode_usage(value: object) -> JobUsage | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = json.loads(value)
    return JobUsage.model_validate(value)


def _frozen_quote(
    usage: JobUsage | None,
) -> tuple[Decimal | None, dict[str, object]]:
    """计价失败只降级原因，不影响任务结果和已存用量。"""
    try:
        quote = pricing.quote_usage(usage)
    except Exception as error:  # noqa: BLE001
        logger.warning("任务计价失败: %s", type(error).__name__)
        return None, {"version": 1, "status": "error", "reason": "pricing_failed"}
    return quote.amount_cny, quote.snapshot


def _as_partial_usage(usage: JobUsage) -> JobUsage:
    """运行中或沿用的用量不能冒充完整，完整覆盖降为部分。"""
    if usage.coverage != "complete":
        return usage
    return usage.model_copy(update={"coverage": "partial"})


def _ai_report_fields(
    existing: asyncpg.Record, report: JobReport, *, terminal: bool
) -> tuple[
    int | None, dict[str, object] | None, Decimal | None, dict[str, object] | None
]:
    """只有库内标记为 AI 的任务才写统计，缺失值沿用已存快照。"""
    if not existing["is_ai"]:
        return None, None, None, None
    # 缺失快照不抹掉运行中已知的部分用量
    duration_ms = report.duration_ms
    if duration_ms is None:
        duration_ms = existing["duration_ms"]
    reused = report.usage is None
    usage = _decode_usage(existing["usage"]) if reused else report.usage
    if usage is not None and (reused or not terminal):
        usage = _as_partial_usage(usage)
    usage_json = None if usage is None else usage.model_dump(mode="json")
    cost: Decimal | None = None
    snapshot: dict[str, object] | None = None
    if terminal:
        cost, snapshot = _frozen_quote(usage)
    return duration_ms, usage_json, cost, snapshot


def _job(row: asyncpg.Record) -> Job:
    return Job(
        id=row["id"],
        device_id=row["device_id"],
        device_name=row["device_name"],
        binding_id=row["binding_id"],
        identity=_identity(row),
        program=row["program"],
        title=row["title"],
        action=row["action"],
        params=row["params"],
        state=JobState(row["state"]),
        detail=row["detail"],
        summary=row["summary"],
        origin_msg_id=row["origin_msg_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        finished_at=row["finished_at"],
        notify_state=NotifyState(row["notify_state"]),
        result=row["result"],
        unverified=row["unverified"],
        reply_msg_id=row["reply_msg_id"],
        reply_at=row["reply_at"],
        is_ai=bool(row["is_ai"]),
        duration_ms=row["duration_ms"],
        usage=_decode_usage(row["usage"]),
        estimated_cost_cny=row["estimated_cost_cny"],
        pricing_snapshot=row["pricing_snapshot"],
    )


# ── 设备 ──────────────────────────────────────────────────


async def register_device(
    pool: asyncpg.Pool, name: str, token_hash: str
) -> Device | None:
    """登记一台还没有绑定的电脑；None 表示未绑定的设备已满。"""
    async with pool.acquire() as conn, conn.transaction():
        # 串行化登记，数量上限才算得准
        await conn.execute("SELECT pg_advisory_xact_lock(hashtext('pc_register'), 0)")
        unbound = await conn.fetchval(
            """
            SELECT count(*) FROM pc_devices d WHERE NOT EXISTS
                (SELECT 1 FROM pc_bindings b WHERE b.device_id = d.id)
            """
        )
        if unbound >= MAX_UNBOUND_DEVICES:
            return None
        row = await conn.fetchrow(
            f"""
            INSERT INTO pc_devices (name, token_hash, last_seen_at)
            VALUES ($1, $2, now())
            RETURNING {_DEVICE_COLUMNS}
            """,
            name,
            token_hash,
        )
    return _device(row)


async def purge_unbound(
    pool: asyncpg.Pool, older_than: timedelta, online: set[int]
) -> int:
    """删掉没有绑定、不在线且太久没露面的设备，返回删除数。"""
    # 与 add_binding 并发时靠它先刷新 last_seen_at：本语句等到行锁后
    # 会按新行复查时间条件
    rows = await pool.fetch(
        """
        DELETE FROM pc_devices d
         WHERE coalesce(d.last_seen_at, d.created_at) < now() - $1::interval
           AND NOT (d.id = ANY($2::bigint[]))
           AND NOT EXISTS
               (SELECT 1 FROM pc_bindings b WHERE b.device_id = d.id)
        RETURNING d.id
        """,
        older_than,
        list(online),
    )
    return len(rows)


async def authenticate(
    pool: asyncpg.Pool, device_id: int, token_hash: str
) -> Device | None:
    """令牌正确时刷新最后在线时间并返回设备。"""
    row = await pool.fetchrow(
        f"""
        UPDATE pc_devices SET last_seen_at=now()
         WHERE id=$1 AND token_hash=$2
        RETURNING {_DEVICE_COLUMNS}
        """,
        device_id,
        token_hash,
    )
    return None if row is None else _device(row)


async def touch_device(pool: asyncpg.Pool, device_id: int) -> None:
    """刷新最后在线时间（断开连接时调用）。"""
    await pool.execute(
        "UPDATE pc_devices SET last_seen_at=now() WHERE id=$1", device_id
    )


# ── 绑定 ──────────────────────────────────────────────────


async def _refusal(
    conn: asyncpg.pool.PoolConnectionProxy | asyncpg.Pool,
    device_id: int,
    identity: Identity,
) -> BindRefusal | None:
    row = await conn.fetchrow(
        """
        WITH mine AS (
            SELECT b.device_id, d.name
              FROM pc_bindings b JOIN pc_devices d ON d.id = b.device_id
             WHERE b.bot_id=$2 AND b.group_openid=$3 AND b.openid=$4
        )
        SELECT
            EXISTS (SELECT 1 FROM mine WHERE device_id=$1) AS already,
            (SELECT count(*) FROM mine) AS devices,
            (SELECT count(*) FROM pc_bindings WHERE device_id=$1) AS bindings,
            EXISTS (
                SELECT 1 FROM mine, pc_devices d
                 WHERE d.id=$1 AND lower(mine.name) = lower(d.name)
            ) AS same_name
        """,
        device_id,
        identity.bot_id,
        identity.group_openid,
        identity.openid,
    )
    if row["already"]:
        return BindRefusal.ALREADY_BOUND
    if row["devices"] >= MAX_DEVICES:
        return BindRefusal.DEVICE_LIMIT
    if row["bindings"] >= MAX_BINDINGS:
        return BindRefusal.BINDING_LIMIT
    if row["same_name"]:
        return BindRefusal.SAME_NAME
    return None


async def check_binding(
    pool: asyncpg.Pool, device_id: int, identity: Identity
) -> BindRefusal | None:
    """收到配对码时的预检查；以 ``add_binding`` 里的复查为准。"""
    return await _refusal(pool, device_id, identity)


async def add_binding(
    pool: asyncpg.Pool, device_id: int, identity: Identity
) -> Binding | BindRefusal:
    """检查上限与重名后写入绑定。设备已删除时抛 ``DeviceGoneError``。"""
    key = json.dumps([identity.bot_id, identity.group_openid, identity.openid])
    async with pool.acquire() as conn, conn.transaction():
        # 串行化同一身份的绑定，数量上限和重名才判得准
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('pc_bindings'), hashtext($1::text))",
            key,
        )
        # 锁住设备行（串行化同一电脑的绑定），并挡住并发的清理
        device = await conn.fetchrow(
            f"""
            UPDATE pc_devices SET last_seen_at=now() WHERE id=$1
            RETURNING {_DEVICE_COLUMNS}
            """,
            device_id,
        )
        if device is None:
            raise DeviceGoneError
        refusal = await _refusal(conn, device_id, identity)
        if refusal is not None:
            return refusal
        row = await conn.fetchrow(
            """
            INSERT INTO pc_bindings (device_id, bot_id, group_openid, openid)
            VALUES ($1, $2, $3, $4)
            RETURNING id, created_at
            """,
            device_id,
            identity.bot_id,
            identity.group_openid,
            identity.openid,
        )
    return Binding(row["id"], _device(device), identity, row["created_at"])


async def list_bindings(pool: asyncpg.Pool, identity: Identity) -> list[Binding]:
    """这个身份能操作的电脑，指令只用它挑选设备。"""
    rows = await pool.fetch(
        f"""
        {_BINDING_SELECT}
         WHERE b.bot_id=$1 AND b.group_openid=$2 AND b.openid=$3 ORDER BY b.id
        """,
        identity.bot_id,
        identity.group_openid,
        identity.openid,
    )
    return [_binding(row) for row in rows]


async def device_bindings(pool: asyncpg.Pool, device_id: int) -> list[Binding]:
    """一台电脑上的全部绑定：会话加载和下发列表用。"""
    rows = await pool.fetch(
        f"{_BINDING_SELECT} WHERE b.device_id=$1 ORDER BY b.id", device_id
    )
    return [_binding(row) for row in rows]


async def delete_binding(
    pool: asyncpg.Pool, binding_id: int, identity: Identity
) -> bool:
    """聊天里解绑：只删自己这一条；它的任务记录级联删除。"""
    row = await pool.fetchrow(
        """
        DELETE FROM pc_bindings
         WHERE id=$1 AND bot_id=$2 AND group_openid=$3 AND openid=$4
        RETURNING id
        """,
        binding_id,
        identity.bot_id,
        identity.group_openid,
        identity.openid,
    )
    return row is not None


async def delete_device_binding(
    pool: asyncpg.Pool, binding_id: int, device_id: int
) -> bool:
    """在电脑上移除：别的设备的绑定视为不存在。"""
    row = await pool.fetchrow(
        "DELETE FROM pc_bindings WHERE id=$1 AND device_id=$2 RETURNING id",
        binding_id,
        device_id,
    )
    return row is not None


# ── 任务 ──────────────────────────────────────────────────


async def create_job(pool: asyncpg.Pool, job: NewJob) -> JobCreation:
    """写入 ``pending`` 任务；绑定已不在时不写。只有 ``CREATED`` 可以下发。"""
    try:
        result = await pool.execute(
            """
            INSERT INTO pc_jobs
                (id, device_id, binding_id, program, title, action, params,
                 state, origin_msg_id, is_ai)
            SELECT $1, b.device_id, b.id, $4, $5, $6, $7, $8, $9, $10
              FROM pc_bindings b WHERE b.id=$3 AND b.device_id=$2
            ON CONFLICT (id) DO NOTHING
            """,
            job.id,
            job.device_id,
            job.binding_id,
            job.program,
            job.title,
            job.action,
            job.params,
            JobState.PENDING.value,
            job.origin_msg_id,
            job.is_ai,
        )
    except asyncpg.ForeignKeyViolationError:
        # 写入途中绑定被删了
        return JobCreation.REVOKED
    if result == "INSERT 0 1":
        return JobCreation.CREATED
    exists = await pool.fetchval("SELECT 1 FROM pc_jobs WHERE id=$1", job.id)
    return JobCreation.DUPLICATE if exists else JobCreation.REVOKED


async def get_job(pool: asyncpg.Pool, job_id: str) -> Job | None:
    row = await pool.fetchrow(
        f"""
        {_JOB_SELECT} FROM pc_jobs j {_JOB_JOIN}
         WHERE j.id=$1
        """,
        job_id,
    )
    return None if row is None else _job(row)


async def apply_report(
    pool: asyncpg.Pool, device_id: int, report: JobReport
) -> Job | None:
    """按客户端上报更新任务，进入终态时同时置为待投递。

    返回 None 表示没有改动：旧序号、任务已是终态、不属于本设备，或状态
    只能由服务端写。终态上报即使返回 None 也应回 ``job_ack``，否则客户端
    会一直补报。
    """
    if report.state in _SERVER_STATES:
        return None
    terminal = report.state.is_terminal
    async with pool.acquire() as conn, conn.transaction():
        # 锁住任务行，避免并发上报用旧快照覆盖新数据或重复计价
        existing = await conn.fetchrow(
            """
            SELECT is_ai, duration_ms, usage FROM pc_jobs
             WHERE id=$1 AND device_id=$2 AND state IN ('pending', 'running')
               AND seq < $3
             FOR UPDATE
            """,
            report.job_id,
            device_id,
            report.seq,
        )
        if existing is None:
            return None
        duration_ms, usage_json, cost, snapshot = _ai_report_fields(
            existing, report, terminal=terminal
        )
        # finished_at 用客户端时间（离线完成后补报时用时才对），限制在
        # [创建时间, 现在] 以内抵消时钟偏差
        row = await conn.fetchrow(
            f"""
            WITH j AS (
                UPDATE pc_jobs SET
                    state=$3, detail=$4, summary=$5, seq=$6, updated_at=now(),
                    finished_at=CASE WHEN $7::boolean THEN greatest(created_at,
                        least(coalesce(to_timestamp($8::double precision), now()),
                              now())) END,
                    notify_state=CASE WHEN $7::boolean THEN $9
                        ELSE notify_state END,
                    result=$10, unverified=$11,
                    duration_ms=CASE WHEN is_ai THEN $12 ELSE duration_ms END,
                    usage=CASE WHEN is_ai THEN $13::jsonb ELSE usage END,
                    estimated_cost_cny=CASE WHEN is_ai AND $7::boolean
                        THEN $14 ELSE estimated_cost_cny END,
                    pricing_snapshot=CASE WHEN is_ai AND $7::boolean
                        THEN $15::jsonb ELSE pricing_snapshot END
                 WHERE id=$1 AND device_id=$2
                   AND state IN ('pending', 'running')
                   AND seq < $6
                RETURNING *
            )
            {_JOB_SELECT} FROM j {_JOB_JOIN}
            """,
            report.job_id,
            device_id,
            report.state.value,
            report.detail,
            report.summary,
            report.seq,
            terminal,
            report.finished_at,
            NotifyState.PENDING.value,
            report.result,
            report.unverified,
            duration_ms,
            usage_json,
            cost,
            snapshot,
        )
        return None if row is None else _job(row)


async def reject_job(
    pool: asyncpg.Pool, device_id: int, job_id: str, message: str
) -> Job | None:
    """客户端拒绝执行。原因已在指令回复里给出，所以不进投递队列。"""
    row = await pool.fetchrow(
        f"""
        WITH j AS (
            UPDATE pc_jobs SET
                state=$3, summary=$4, updated_at=now(), finished_at=now()
             WHERE id=$1 AND device_id=$2 AND state='pending'
            RETURNING *
        )
        {_JOB_SELECT} FROM j {_JOB_JOIN}
        """,
        job_id,
        device_id,
        JobState.REJECTED.value,
        message,
    )
    return None if row is None else _job(row)


async def close_missing_jobs(
    pool: asyncpg.Pool, device_id: int, known: set[str]
) -> list[Job]:
    """对账：客户端没有记录且创建超过 30 秒的未结束任务标为 ``lost``。"""
    rows = await pool.fetch(
        f"""
        WITH j AS (
            UPDATE pc_jobs SET
                state=$3, updated_at=now(), finished_at=now(), notify_state=$4
             WHERE device_id=$1 AND state IN ('pending', 'running')
               AND NOT (id = ANY($2::text[]))
               AND created_at < now() - make_interval(secs => $5)
            RETURNING *
        )
        {_JOB_SELECT} FROM j {_JOB_JOIN}
        ORDER BY j.created_at
        """,
        device_id,
        list(known),
        JobState.LOST.value,
        NotifyState.PENDING.value,
        LOST_GRACE_SECONDS,
    )
    return [_job(row) for row in rows]


async def close_unstarted_jobs(
    pool: asyncpg.Pool, device_id: int, known: set[str], min_age_seconds: float
) -> list[Job]:
    """复查：仍为 ``pending``、客户端没有记录且足够旧的任务标为 ``lost``。

    不动 ``running``：那可能是对账之后才启动的。
    """
    rows = await pool.fetch(
        f"""
        WITH j AS (
            UPDATE pc_jobs SET
                state=$3, updated_at=now(), finished_at=now(), notify_state=$4
             WHERE device_id=$1 AND state='pending'
               AND NOT (id = ANY($2::text[]))
               AND created_at < now() - make_interval(secs => $5)
            RETURNING *
        )
        {_JOB_SELECT} FROM j {_JOB_JOIN}
        ORDER BY j.created_at
        """,
        device_id,
        list(known),
        JobState.LOST.value,
        NotifyState.PENDING.value,
        min_age_seconds,
    )
    return [_job(row) for row in rows]


async def latest_jobs(pool: asyncpg.Pool, identity: Identity) -> list[Job]:
    """这个身份发起的任务，每台电脑一条。

    正在运行的优先（之后被拒绝的请求不能盖住它），否则最新。
    """
    rows = await pool.fetch(
        f"""
        {_JOB_SELECT}
          FROM pc_bindings b
          JOIN pc_devices d ON d.id = b.device_id
          JOIN LATERAL (
            SELECT * FROM pc_jobs
             WHERE device_id = b.device_id AND binding_id = b.id
             ORDER BY (state = 'running') DESC, created_at DESC
             LIMIT 1
          ) j ON true
         WHERE b.bot_id=$1 AND b.group_openid=$2 AND b.openid=$3
         ORDER BY b.id
        """,
        identity.bot_id,
        identity.group_openid,
        identity.openid,
    )
    return [_job(row) for row in rows]


async def running_binding(pool: asyncpg.Pool, device_id: int) -> int | None:
    """这台电脑正在跑的任务属于哪个绑定；没有在跑的返回 None。"""
    return await pool.fetchval(
        """
        SELECT binding_id FROM pc_jobs WHERE device_id=$1 AND state=$2
         ORDER BY created_at DESC LIMIT 1
        """,
        device_id,
        JobState.RUNNING.value,
    )


async def undelivered(pool: asyncpg.Pool, bot_id: str) -> list[Job]:
    """该机器人待投递的结果。"""
    rows = await pool.fetch(
        f"""
        {_JOB_SELECT} FROM pc_jobs j {_JOB_JOIN}
         WHERE b.bot_id=$1 AND j.notify_state=$2
         ORDER BY j.finished_at
        """,
        bot_id,
        NotifyState.PENDING.value,
    )
    return [_job(row) for row in rows]


async def failed_notifications(pool: asyncpg.Pool, identity: Identity) -> list[Job]:
    """没送到的结果，在同一身份下次发 ``/pc`` 时带出。"""
    rows = await pool.fetch(
        f"""
        {_JOB_SELECT} FROM pc_jobs j {_JOB_JOIN}
         WHERE b.bot_id=$1 AND b.group_openid=$2 AND b.openid=$3
           AND j.notify_state=$4
         ORDER BY j.finished_at
        """,
        identity.bot_id,
        identity.group_openid,
        identity.openid,
        NotifyState.FAILED.value,
    )
    return [_job(row) for row in rows]


async def set_notify_state(pool: asyncpg.Pool, job_id: str, state: NotifyState) -> None:
    await pool.execute(
        "UPDATE pc_jobs SET notify_state=$2, updated_at=now() WHERE id=$1",
        job_id,
        state.value,
    )


async def set_reply(
    pool: asyncpg.Pool, job_id: str, binding_id: int, msg_id: str
) -> None:
    """记下发起人刚用来回答的消息；任务不属于该绑定时不写。"""
    await pool.execute(
        """
        UPDATE pc_jobs SET reply_msg_id=$3, reply_at=now(), updated_at=now()
         WHERE id=$1 AND binding_id=$2
        """,
        job_id,
        binding_id,
        msg_id,
    )

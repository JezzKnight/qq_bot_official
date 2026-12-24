"""设备与任务的 PostgreSQL 读写。

传入的连接池要注册 jsonb codec（与 ``PgRepository`` 一致）。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

from qq_bot.pc.binding import Owner
from qq_bot.pc.protocol import ActionParams, JobReport, JobState

if TYPE_CHECKING:
    from datetime import datetime

    import asyncpg

MAX_DEVICES = 5
# 刚下发的任务可能还没进客户端的记录，对账时先放过
LOST_GRACE_SECONDS = 30

_SERVER_STATES = frozenset({JobState.PENDING, JobState.REJECTED, JobState.LOST})

_DEVICE_COLUMNS = "id, bot_id, user_openid, name, last_seen_at"
_JOB_SELECT = """
    SELECT j.id, j.device_id, d.name AS device_name, d.bot_id, d.user_openid,
           j.program, j.title, j.action, j.params, j.state, j.detail, j.summary,
           j.origin_msg_id, j.created_at, j.updated_at, j.finished_at,
           j.notify_state
"""


class NotifyState(str, Enum):
    NONE = "none"
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"


class DeviceLimitError(Exception):
    """该用户的电脑数量已到上限。"""


@dataclass(frozen=True)
class Device:
    id: int
    owner: Owner
    name: str
    last_seen_at: datetime | None


@dataclass(frozen=True)
class NewJob:
    id: str
    device_id: int
    program: str
    title: str
    action: str
    params: ActionParams
    origin_msg_id: str


@dataclass(frozen=True)
class Job:
    id: str
    device_id: int
    device_name: str
    owner: Owner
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


def job_id_for(bot_id: str, message_id: str) -> str:
    """任务号由 QQ 消息推出，同一条消息重复到达得到同一个号。"""
    return hashlib.sha256(f"{bot_id}:{message_id}".encode()).hexdigest()[:16]


def _device(row: asyncpg.Record) -> Device:
    return Device(
        id=row["id"],
        owner=Owner(row["bot_id"], row["user_openid"]),
        name=row["name"],
        last_seen_at=row["last_seen_at"],
    )


def _job(row: asyncpg.Record) -> Job:
    return Job(
        id=row["id"],
        device_id=row["device_id"],
        device_name=row["device_name"],
        owner=Owner(row["bot_id"], row["user_openid"]),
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
    )


# ── 设备 ──────────────────────────────────────────────────


async def bind_device(
    pool: asyncpg.Pool, owner: Owner, name: str, token_hash: str
) -> Device:
    """登记电脑。同名视为重装，换新令牌；超过上限抛 ``DeviceLimitError``。"""
    async with pool.acquire() as conn, conn.transaction():
        # 串行化同一用户的绑定，数量上限才算得准
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('pc_devices'), hashtext($1::text))",
            f"{owner.bot_id}:{owner.user_openid}",
        )
        row = await conn.fetchrow(
            f"""
            UPDATE pc_devices SET name=$3, token_hash=$4, last_seen_at=now()
             WHERE bot_id=$1 AND user_openid=$2 AND lower(name)=lower($3)
            RETURNING {_DEVICE_COLUMNS}
            """,
            owner.bot_id,
            owner.user_openid,
            name,
            token_hash,
        )
        if row is None:
            count = await conn.fetchval(
                "SELECT count(*) FROM pc_devices WHERE bot_id=$1 AND user_openid=$2",
                owner.bot_id,
                owner.user_openid,
            )
            if count >= MAX_DEVICES:
                raise DeviceLimitError
            row = await conn.fetchrow(
                f"""
                INSERT INTO pc_devices
                    (bot_id, user_openid, name, token_hash, last_seen_at)
                VALUES ($1, $2, $3, $4, now())
                RETURNING {_DEVICE_COLUMNS}
                """,
                owner.bot_id,
                owner.user_openid,
                name,
                token_hash,
            )
    return _device(row)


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


async def list_devices(pool: asyncpg.Pool, owner: Owner) -> list[Device]:
    rows = await pool.fetch(
        f"""
        SELECT {_DEVICE_COLUMNS} FROM pc_devices
         WHERE bot_id=$1 AND user_openid=$2 ORDER BY id
        """,
        owner.bot_id,
        owner.user_openid,
    )
    return [_device(row) for row in rows]


async def delete_device(pool: asyncpg.Pool, owner: Owner, name: str) -> Device | None:
    """解绑；任务记录随设备级联删除。"""
    row = await pool.fetchrow(
        f"""
        DELETE FROM pc_devices
         WHERE bot_id=$1 AND user_openid=$2 AND lower(name)=lower($3)
        RETURNING {_DEVICE_COLUMNS}
        """,
        owner.bot_id,
        owner.user_openid,
        name,
    )
    return None if row is None else _device(row)


# ── 任务 ──────────────────────────────────────────────────


async def create_job(pool: asyncpg.Pool, job: NewJob) -> bool:
    """写入 ``pending`` 任务；返回 False 表示同一消息重复到达。"""
    result = await pool.execute(
        """
        INSERT INTO pc_jobs
            (id, device_id, program, title, action, params, state, origin_msg_id)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
        ON CONFLICT (id) DO NOTHING
        """,
        job.id,
        job.device_id,
        job.program,
        job.title,
        job.action,
        job.params,
        JobState.PENDING.value,
        job.origin_msg_id,
    )
    return result == "INSERT 0 1"


async def get_job(pool: asyncpg.Pool, job_id: str) -> Job | None:
    row = await pool.fetchrow(
        f"""
        {_JOB_SELECT} FROM pc_jobs j JOIN pc_devices d ON d.id = j.device_id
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
    # finished_at 用客户端时间（离线完成后补报时用时才对），限制在
    # [创建时间, 现在] 以内抵消时钟偏差
    row = await pool.fetchrow(
        f"""
        WITH j AS (
            UPDATE pc_jobs SET
                state=$3, detail=$4, summary=$5, seq=$6, updated_at=now(),
                finished_at=CASE WHEN $7::boolean THEN greatest(created_at,
                    least(coalesce(to_timestamp($8::double precision), now()),
                          now())) END,
                notify_state=CASE WHEN $7::boolean THEN $9 ELSE notify_state END
             WHERE id=$1 AND device_id=$2 AND state IN ('pending', 'running')
               AND seq < $6
            RETURNING *
        )
        {_JOB_SELECT} FROM j JOIN pc_devices d ON d.id = j.device_id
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
        {_JOB_SELECT} FROM j JOIN pc_devices d ON d.id = j.device_id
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
        {_JOB_SELECT} FROM j JOIN pc_devices d ON d.id = j.device_id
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
        {_JOB_SELECT} FROM j JOIN pc_devices d ON d.id = j.device_id
        ORDER BY j.created_at
        """,
        device_id,
        list(known),
        JobState.LOST.value,
        NotifyState.PENDING.value,
        min_age_seconds,
    )
    return [_job(row) for row in rows]


async def latest_jobs(pool: asyncpg.Pool, owner: Owner) -> list[Job]:
    """每台电脑一条：正在运行的优先（之后被拒绝的请求不能盖住它），否则最新。"""
    rows = await pool.fetch(
        f"""
        {_JOB_SELECT}
          FROM pc_devices d
          JOIN LATERAL (
            SELECT * FROM pc_jobs WHERE device_id = d.id
             ORDER BY (state = 'running') DESC, created_at DESC
             LIMIT 1
          ) j ON true
         WHERE d.bot_id=$1 AND d.user_openid=$2
         ORDER BY d.id
        """,
        owner.bot_id,
        owner.user_openid,
    )
    return [_job(row) for row in rows]


async def undelivered(pool: asyncpg.Pool, bot_id: str) -> list[Job]:
    """该机器人待投递的结果。"""
    rows = await pool.fetch(
        f"""
        {_JOB_SELECT} FROM pc_jobs j JOIN pc_devices d ON d.id = j.device_id
         WHERE d.bot_id=$1 AND j.notify_state=$2
         ORDER BY j.finished_at
        """,
        bot_id,
        NotifyState.PENDING.value,
    )
    return [_job(row) for row in rows]


async def failed_notifications(pool: asyncpg.Pool, owner: Owner) -> list[Job]:
    """主动消息没送到的结果，在用户下次发 ``/pc`` 时带出。"""
    rows = await pool.fetch(
        f"""
        {_JOB_SELECT} FROM pc_jobs j JOIN pc_devices d ON d.id = j.device_id
         WHERE d.bot_id=$1 AND d.user_openid=$2 AND j.notify_state=$3
         ORDER BY j.finished_at
        """,
        owner.bot_id,
        owner.user_openid,
        NotifyState.FAILED.value,
    )
    return [_job(row) for row in rows]


async def set_notify_state(pool: asyncpg.Pool, job_id: str, state: NotifyState) -> None:
    await pool.execute(
        "UPDATE pc_jobs SET notify_state=$2, updated_at=now() WHERE id=$1",
        job_id,
        state.value,
    )

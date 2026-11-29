"""GBF 数据定时刷新：探测变更 → 重建快照 → 灌进 PostgreSQL。

接入方式：``bot.py`` 初始化后由插件在 ``on_startup`` 调 ``start_gbf_refresh()``，
``on_shutdown`` 调 ``stop_gbf_refresh()``。

环境变量：
- ``GBF_REFRESH_ENABLED``        是否启用，默认 ``true``
- ``GBF_REFRESH_INTERVAL_HOURS`` 刷新间隔小时数，默认 ``6``
- ``GBF_DATA_DIR``               数据目录，默认 ``<项目根>/data/gbf``

刷新逻辑是「便宜的重建」：每轮先花一次请求问 Data 命名空间有没有变，
变了才重跑 pull（增量，角色页技能按 recentchanges 补抓），再整表灌库。
没有任何变化时，一轮只花 1 个请求。
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
from pathlib import Path
from typing import Any

from huijiwiki import BuildLayout, PullOptions, WikiClient, get_game, refresh_once
from huijiwiki.db import ensure_schema, load_build

from qq_bot.services.memory_writing import get_memory

logger = logging.getLogger(__name__)

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
_DEFAULT_INTERVAL_HOURS = 6.0


class _State:
    """模块级单例：保存后台任务句柄。"""

    task: asyncio.Task[None] | None = None


_state = _State()


def refresh_enabled() -> bool:
    """``GBF_REFRESH_ENABLED``，默认开启。"""
    raw = os.getenv("GBF_REFRESH_ENABLED", "true").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def refresh_interval_hours() -> float:
    """``GBF_REFRESH_INTERVAL_HOURS``，非法值退回默认 6 小时。"""
    raw = os.getenv("GBF_REFRESH_INTERVAL_HOURS", "").strip()
    if not raw:
        return _DEFAULT_INTERVAL_HOURS
    try:
        hours = float(raw)
    except ValueError:
        return _DEFAULT_INTERVAL_HOURS
    return hours if hours > 0 else _DEFAULT_INTERVAL_HOURS


def gbf_data_dir() -> Path:
    """``GBF_DATA_DIR`` 优先，默认项目根下的 ``data/gbf``。"""
    configured = os.getenv("GBF_DATA_DIR", "").strip()
    return Path(configured).expanduser() if configured else _PROJECT_ROOT / "data/gbf"


async def refresh_and_load() -> dict[str, Any] | None:
    """跑一轮刷新并灌库；没有变化或数据目录未初始化时返回 None。

    返回 ``{"version": ..., "characters": ..., "abilities": ...}`` 便于日志与测试断言。
    """
    layout = BuildLayout(root=gbf_data_dir())
    if not layout.state_file.exists():
        logger.info(
            "GBF 数据目录尚未初始化（缺少 %s），跳过自动刷新", layout.state_file
        )
        return None

    repo = await get_memory()
    if repo is None:
        logger.warning("记忆库不可用，跳过 GBF 数据刷新")
        return None

    spec = get_game("gbf")
    client = WikiClient(spec)
    try:
        version = await refresh_once(
            client,
            layout,
            spec,
            PullOptions(with_abilities=True, image_limit=50),
        )
    finally:
        await client.aclose()
    if version is None:
        return None

    await ensure_schema(repo.pool)
    stats = await load_build(repo.pool, layout, version)
    logger.info(
        "GBF 数据已刷新：版本 %s，角色 %s 条，技能 %s 条",
        version,
        stats.characters,
        stats.abilities,
    )
    return {
        "version": version,
        "characters": stats.characters,
        "abilities": stats.abilities,
    }


async def _refresh_loop() -> None:
    """常驻循环：每轮刷新一次，然后按间隔（±10% 抖动）休眠。"""
    interval = refresh_interval_hours() * 3600
    while True:
        try:
            await refresh_and_load()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("GBF 数据刷新失败，将在下个周期重试")
        await asyncio.sleep(interval * random.uniform(0.9, 1.1))


def start_gbf_refresh() -> None:
    """启动后台刷新任务（幂等；未启用或已在跑时直接返回）。"""
    if not refresh_enabled():
        logger.info("GBF 自动刷新已关闭（GBF_REFRESH_ENABLED=false）")
        return
    if _state.task is not None and not _state.task.done():
        return
    _state.task = asyncio.create_task(_refresh_loop(), name="gbf-refresh")
    logger.info("GBF 自动刷新已启动：每 %.1f 小时检查一次", refresh_interval_hours())


def stop_gbf_refresh() -> None:
    """取消后台刷新任务（幂等）。"""
    task = _state.task
    _state.task = None
    if task is not None and not task.done():
        task.cancel()

"""GBF 数据定时刷新：探测变更 → 重建快照 → 灌进 PostgreSQL。

接入方式：``bot.py`` 初始化后由插件在 ``on_startup`` 调 ``start_gbf_refresh()``，
``on_shutdown`` 调 ``stop_gbf_refresh()``。

配置来源：``config/gbf.yaml``（``refresh.enabled`` / ``refresh.interval_hours`` /
``refresh.data_dir``），环境变量 ``GBF_REFRESH_ENABLED``、
``GBF_REFRESH_INTERVAL_HOURS``、``GBF_DATA_DIR`` 可覆盖；每轮刷新前重新读取
yaml，改完不必重启。

刷新逻辑是「便宜的重建」：每轮先花一次请求问 Data 命名空间有没有变，
变了才重跑 pull（增量，角色页技能按 recentchanges 补抓），再整表灌库。
没有任何变化时，一轮只花 1 个请求。
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import TYPE_CHECKING, Any

from huijiwiki import (
    BuildLayout,
    PullOptions,
    StorageSettings,
    WikiClient,
    get_game,
    open_store,
    refresh_once,
    sync_images,
)
from huijiwiki.db import ensure_schema, load_build

from qq_bot.services.gbf_config import reload_gbf_config
from qq_bot.services.memory_writing import get_memory

if TYPE_CHECKING:
    from pathlib import Path

    from qq_bot.services.gbf_config import GbfConfig

logger = logging.getLogger(__name__)


class _State:
    """模块级单例：保存后台任务句柄。"""

    task: asyncio.Task[None] | None = None


_state = _State()


def _config():
    """读最新配置（yaml + 环境变量），供启动与每轮循环使用。"""
    return reload_gbf_config()


def _open_store(config: GbfConfig, layout: BuildLayout):
    """按配置打开对象存储；没启用就返回 None。"""
    if not config.storage_enabled:
        return None
    settings = StorageSettings(
        backend=config.storage_backend,
        endpoint=config.s3_endpoint,
        bucket=config.s3_bucket,
        region=config.s3_region,
        prefix=config.s3_prefix,
    )
    try:
        return open_store(settings, local_root=layout.thumbs_dir)
    except Exception:  # 存储配错不应该拖垮刷新的数据部分
        logger.exception("对象存储配置不可用，本轮只落本地")
        return None


def refresh_enabled() -> bool:
    """是否启用自动刷新（config/gbf.yaml 的 refresh.enabled）。"""
    return _config().enabled


def refresh_interval_hours() -> float:
    """刷新间隔小时数（config/gbf.yaml 的 refresh.interval_hours）。"""
    return _config().interval_hours


def gbf_data_dir() -> Path:
    """数据目录（config/gbf.yaml 的 refresh.data_dir）。"""
    return _config().data_dir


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
    config = _config()
    store = _open_store(config, layout)
    client = WikiClient(spec)
    try:
        version = await refresh_once(
            client,
            layout,
            spec,
            PullOptions(with_abilities=True, image_limit=50, upload=store),
        )
    finally:
        await client.aclose()
    if version is None:
        return None

    if store is not None:
        # 首次接入或本地遗留的图，补传一次；之后每轮只传新抓到的
        await sync_images(store, layout, spec)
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
        "weapons": stats.weapons,
        "summons": stats.summons,
    }


async def _refresh_loop() -> None:
    """常驻循环：每轮刷新一次，然后按间隔（±10% 抖动）休眠。

    间隔每轮重新读取配置，改 ``config/gbf.yaml`` 后下一轮即生效。
    """
    while True:
        try:
            await refresh_and_load()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("GBF 数据刷新失败，将在下个周期重试")
        await asyncio.sleep(refresh_interval_hours() * 3600 * random.uniform(0.9, 1.1))


def start_gbf_refresh() -> None:
    """启动后台刷新任务（幂等；未启用或已在跑时直接返回）。"""
    if not refresh_enabled():
        logger.info("GBF 自动刷新已关闭（GBF_REFRESH_ENABLED=false）")
        return
    if _state.task is not None and not _state.task.done():
        return
    _state.task = asyncio.create_task(_refresh_loop(), name="gbf-refresh")
    config = _config()
    logger.info(
        "GBF 自动刷新已启动：每 %.1f 小时检查一次（数据目录 %s）",
        config.interval_hours,
        config.data_dir,
    )


def stop_gbf_refresh() -> None:
    """取消后台刷新任务（幂等）。"""
    task = _state.task
    _state.task = None
    if task is not None and not task.done():
        task.cancel()

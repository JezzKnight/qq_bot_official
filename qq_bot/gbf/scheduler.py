"""轻量轮询：机器人进程内定时探测 Data 页，有变化才重建。

用法（在 nonebot 启动钩子里起一个后台任务）::

    from qq_bot.gbf.scheduler import start_refresh_task

    start_refresh_task(interval_seconds=6 * 3600)

探测本身只有 1 个 API 请求；只有真的变了才会拉正文与图片，避免频繁打站点。
"""

from __future__ import annotations

import asyncio
import logging
import random

from qq_bot.gbf.build import BuildError, check, pull
from qq_bot.gbf.client import GbfClient, GbfError
from qq_bot.gbf.config import BuildLayout

logger = logging.getLogger(__name__)

DEFAULT_INTERVAL = 6 * 3600
JITTER_RATIO = 0.1


async def refresh_once(layout: BuildLayout | None = None) -> bool:
    """探测一次；需要重建时顺带 pull。返回是否发生了重建。"""
    layout = layout or BuildLayout()
    client = GbfClient()
    try:
        result = await check(client, layout)
        logger.info("GBF 探测：%s", result.describe())
        if not result.stale_pages:
            return False
        pulled = await pull(
            client,
            layout,
            image_limit=200,
            # check 已经更新过游标，这里按已知变化强制抓表即可。
            force=True,
        )
    except (GbfError, BuildError) as exc:
        logger.warning("GBF 刷新失败：%s", exc)
        return False
    else:
        logger.info("GBF 重建完成：%s", pulled.describe())
        return True
    finally:
        await client.aclose()


async def _refresh_loop(interval: int, layout: BuildLayout | None) -> None:
    while True:
        await refresh_once(layout)
        jitter = interval * JITTER_RATIO
        await asyncio.sleep(interval + random.uniform(-jitter, jitter))


def start_refresh_task(
    *,
    interval_seconds: int = DEFAULT_INTERVAL,
    layout: BuildLayout | None = None,
) -> asyncio.Task[None]:
    """启动后台轮询任务（调用方负责持有/取消）。"""
    return asyncio.create_task(
        _refresh_loop(interval_seconds, layout), name="gbf-refresh"
    )

"""定时刷新：先探测改动，确有变化再重建。"""

from __future__ import annotations

import logging
import random
from dataclasses import replace
from typing import TYPE_CHECKING

import anyio

from huijiwiki.build import PullOptions, check, pull

if TYPE_CHECKING:
    from huijiwiki.adapter import GameSpec
    from huijiwiki.client import WikiClient
    from huijiwiki.config import BuildLayout

logger = logging.getLogger(__name__)


async def refresh_once(
    client: WikiClient,
    layout: BuildLayout,
    spec: GameSpec,
    options: PullOptions | None = None,
) -> str | None:
    """探测并（在需要时）重建；返回新版本号，无事可做返回 None。

    探测本身只花一次请求；只有已接入的数据表真的变了才动数据。
    ``options`` 用于指定重建时的抓取开关（如是否带角色页技能）。
    """
    result = await check(client, layout, spec)
    if not result.stale_pages:
        logger.info("无需更新：%s", result.describe())
        return None
    opts = replace(options or PullOptions(), force=True)
    pull_result = await pull(client, layout, spec, opts)
    logger.info("已重建 %s：%s", spec.key, pull_result.describe())
    return pull_result.version


async def start_refresh_task(
    client: WikiClient,
    layout: BuildLayout,
    spec: GameSpec,
    interval_seconds: float = 6 * 3600,
) -> None:
    """后台循环：进入前先跑一次，之后按间隔（±10% 抖动）重复。

    失败只记 warning，不中断循环——http 抖动不该把定时器打死。
    """
    while True:
        try:
            await refresh_once(client, layout, spec)
        except Exception:
            logger.warning("定时刷新失败（%s）", spec.key, exc_info=True)
        # 抖动无需密码学随机
        jitter = interval_seconds * random.uniform(0.9, 1.1)
        await anyio.sleep(jitter)


def spawn_refresh_task(
    client: WikiClient,
    layout: BuildLayout,
    spec: GameSpec,
    interval_seconds: float = 6 * 3600,
) -> object:
    """在已运行的事件循环里挂一个后台任务（非阻塞）。"""
    return anyio.lowlevel.spawn_system_task(  # type: ignore[no-any-return]
        start_refresh_task, client, layout, spec, interval_seconds
    )

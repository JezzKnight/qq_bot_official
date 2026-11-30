"""GBF 更新记录轮询：发现新的「某天更新了什么」就抓下来入库。

一轮只花 1 个请求（问 SMW 最近几条更新记录），只有出现库里还没有的日期时才
再抓该页面。间隔读 ``config/gbf.yaml`` 的 ``news.interval_minutes``，每轮重读，
改完配置不用重启。
"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any

from huijiwiki import WikiClient, get_game
from huijiwiki.db import ensure_schema, has_news_day, save_news_day
from huijiwiki.feeds.news import fetch_news_day, latest_news_dates

from qq_bot.services.gbf_config import reload_gbf_config
from qq_bot.services.memory_writing import get_memory

logger = logging.getLogger(__name__)


class _State:
    """模块级单例：保存后台任务句柄。"""

    task: asyncio.Task[None] | None = None


_state = _State()


def _config():
    return reload_gbf_config()


def news_enabled() -> bool:
    """是否启用更新记录轮询（config/gbf.yaml 的 news.enabled）。"""
    return _config().news_enabled


def news_interval_minutes() -> float:
    """轮询间隔分钟数（config/gbf.yaml 的 news.interval_minutes）。"""
    return _config().news_interval_minutes


async def sync_news_once() -> dict[str, Any] | None:
    """问一次最近几天，把没入库的抓下来；没有新日期返回 ``None``。"""
    config = _config()
    if not config.news_enabled:
        return None
    repo = await get_memory()
    if repo is None:
        logger.warning("记忆库不可用，跳过更新记录轮询")
        return None
    pool = repo.pool
    client = WikiClient(get_game("gbf"))
    try:
        await ensure_schema(pool)
        dates = await latest_news_dates(client, limit=max(1, config.news_lookback))
        if not dates:
            return None
        saved: list[str] = []
        for day in dates:
            if await has_news_day(pool, day):
                continue
            record, page = await fetch_news_day(client, day)
            await save_news_day(pool, record)
            saved.append(day)
            logger.info("更新记录已入库：%s（%s）", page, day)
    finally:
        await client.aclose()
    if not saved:
        return None
    return {"dates": dates, "saved": saved}


async def _news_loop() -> None:
    """常驻循环：先同步一次，再按间隔（±10% 抖动）休眠。"""
    while True:
        try:
            await sync_news_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("GBF 更新记录轮询失败，将在下个周期重试")
        interval = news_interval_minutes() * 60
        await asyncio.sleep(max(30.0, interval * random.uniform(0.9, 1.1)))


def start_gbf_news() -> None:
    """启动后台轮询任务（幂等；未启用或已在跑时直接返回）。"""
    if not news_enabled():
        logger.info("GBF 更新记录轮询已关闭（news.enabled=false）")
        return
    if _state.task is not None and not _state.task.done():
        return
    _state.task = asyncio.create_task(_news_loop(), name="gbf-news")
    logger.info("GBF 更新记录轮询已启动：每 %.0f 分钟检查一次", news_interval_minutes())


def stop_gbf_news() -> None:
    """取消后台轮询任务（幂等）。"""
    task = _state.task
    _state.task = None
    if task is not None and not task.done():
        task.cancel()

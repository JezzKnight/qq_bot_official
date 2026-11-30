"""GBF 缩略图取图：本地优先，其次对象存储（Silo/S3）。

图片在构建时已经上传到 ``<prefix>/<catalog>/``，这里只负责"按角色/武器/召唤石
取回一张 280x160 的 jpg"：本地有直接读文件，没有就走 S3 GET，再用一个小 LRU
缓存挡住重复查询（同一角色被连问三次不会拉三次）。
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from typing import TYPE_CHECKING

import anyio

if TYPE_CHECKING:
    from pathlib import Path

    from qq_bot.services.gbf_config import GbfConfig

logger = logging.getLogger(__name__)

#: 查询类型 → 对象存储里的目录名
CATALOGS = {"character": "characters", "weapon": "weapons", "summon": "summons"}
_CACHE_LIMIT = 64
_cache: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()

_S3_CLIENT = None


def thumb_name(kind: str, item_id: int, variant: int | None = None) -> str:
    """本地文件名：角色带形态序号，武器/召唤石只有 id。"""
    if kind == "character":
        return f"{item_id}_{variant or 1:02d}.jpg"
    return f"{item_id}.jpg"


def s3_key(
    config: GbfConfig, kind: str, item_id: int, variant: int | None = None
) -> str:
    """对象存储里的对象名。

    wiki 上的文件名带 ``M_`` 前缀（``M_3040147000_01.jpg``），构建阶段上传时
    保留了它，运行期读取必须用同一个名字，否则会拿到 NoSuchKey。
    """
    return f"{config.s3_prefix}/{CATALOGS[kind]}/M_{thumb_name(kind, item_id, variant)}"


def local_thumb(
    root: Path, kind: str, item_id: int, variant: int | None = None
) -> Path:
    return root / "thumbs" / CATALOGS[kind] / thumb_name(kind, item_id, variant)


def _remember(key: tuple[str, int, int], data: bytes) -> bytes:
    _cache[key] = data
    _cache.move_to_end(key)
    while len(_cache) > _CACHE_LIMIT:
        _cache.popitem(last=False)
    return data


def _s3_get(
    config: GbfConfig, kind: str, item_id: int, variant: int | None = None
) -> bytes | None:
    """同步 GET 一张图（cached global client，boto3 client 本身线程安全）。"""
    global _S3_CLIENT  # noqa: PLW0603 - 全进程共用一个连接池
    if _S3_CLIENT is None:
        import boto3

        _S3_CLIENT = boto3.client(
            "s3",
            endpoint_url=config.s3_endpoint,
            region_name=config.s3_region,
            aws_access_key_id=__import__("os").getenv("S3_ACCESS_KEY", ""),
            aws_secret_access_key=__import__("os").getenv("S3_SECRET_KEY", ""),
        )
    key = s3_key(config, kind, item_id, variant)
    try:
        obj = _S3_CLIENT.get_object(Bucket=config.s3_bucket, Key=key)
        return obj["Body"].read()
    except Exception as exc:  # noqa: BLE001 - boto3 的网络/权限异常类型很杂
        logger.warning("S3 取图失败 %s: %s", key, exc)
        return None


async def fetch_thumb(
    config: GbfConfig, kind: str, item_id: int, variant: int | None = None
) -> bytes | None:
    """按类型+id 取缩略图；本地/S3 都没有返回 ``None``。"""
    key = (kind, item_id, variant or 0)
    cached = _cache.get(key)
    if cached is not None:
        _cache.move_to_end(key)
        return cached

    path = local_thumb(config.data_dir, kind, item_id, variant)
    if path.is_file():
        return _remember(key, path.read_bytes())
    if not config.storage_enabled:
        return None
    data = await anyio.to_thread.run_sync(_s3_get, config, kind, item_id, variant)
    return _remember(key, data) if data else None


async def close() -> None:
    """关闭 S3 客户端（测试/退出时调用）。"""
    global _S3_CLIENT  # noqa: PLW0603
    if _S3_CLIENT is not None:
        await asyncio.to_thread(_S3_CLIENT.close)
        _S3_CLIENT = None

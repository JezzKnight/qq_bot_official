"""按 URL 下载图片并预处理为可交给视觉模型的二进制。"""

from __future__ import annotations

import logging

import httpx

from qq_bot.ai.image_prep import shrink_image_for_vision, sniff_image_mime
from qq_bot.ai.types import ImageData
from qq_bot.video.source import is_safe_public_url

logger = logging.getLogger(__name__)

_HTTP_OK = 200


async def download_image(url: str) -> ImageData | None:
    """从图片 URL 下载二进制数据，失败返回 None。"""
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
            resp = await client.get(url)
            if resp.status_code == _HTTP_OK:
                content_type = resp.headers.get("content-type", "image/jpeg")
                # 图床可能给出泛化/错误的 content-type，以字节魔数为准
                content_type = sniff_image_mime(resp.content, fallback=content_type)
                data, content_type = shrink_image_for_vision(resp.content, content_type)
                return ImageData(data=data, mine_type=content_type)
    except Exception:  # noqa: BLE001 —— 下载失败不应影响对话主流程
        logger.info("图片下载失败")
        return None
    return None


async def download_original(
    url: str,
    *,
    max_bytes: int = 32 * 1024 * 1024,
) -> bytes | None:
    """流式下载安全公网 URL 的原始字节，失败返回 None。

    只允许直接 HTTP(S) 公网地址；限制总字节数并保留原始响应字节，不做压缩、
    转码或裁剪。日志只记录失败类别，不输出可能带签名的 URL。
    """
    limit = int(max_bytes)
    if limit <= 0 or not is_safe_public_url(url):
        logger.info("媒体下载拒绝：地址或大小限制无效")
        return None

    try:
        async with (
            httpx.AsyncClient(
                timeout=httpx.Timeout(15.0),
                follow_redirects=False,
            ) as client,
            client.stream("GET", url) as resp,
        ):
            if resp.status_code != _HTTP_OK:
                logger.info("媒体下载失败：HTTP 状态 %s", resp.status_code)
                return None
            try:
                declared = int(resp.headers.get("content-length", "0"))
            except ValueError:
                declared = 0
            if declared > limit:
                logger.info("媒体下载失败：声明大小超出上限")
                return None
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                if not chunk:
                    continue
                total += len(chunk)
                if total > limit:
                    logger.info("媒体下载失败：响应大小超出上限")
                    return None
                chunks.append(chunk)
            return b"".join(chunks)
    except Exception:  # noqa: BLE001 —— 下载失败不应影响主流程
        logger.info("媒体下载失败：请求异常")
        return None

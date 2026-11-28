"""GameKee 平台的 HTTP 客户端：同一 API 承载多个游戏的数据。

要点（全部来自实测）：

- 角色总表 URL 由 ``/v1/bdRoster/query-role-list-json`` 给出，请求必须带
  ``game-alias`` 头（如 ``zsca2``）；返回的 ``json_url`` 是协议相对地址。
- ``api-cdn`` 的请求必须带**根路径** Referer（``https://www.gamekee.com/``）与
  Origin，否则回 HTTP 567 拦截页；带子路径前缀反而会被拒。
- 总表支持 ETag + ``If-None-Match``，没变时 304 且 0 字节。
- 图片在 ``cdnimg-v2`` 上，同样要 Referer；追加
  ``?x-oss-process=image/format,webp`` 可把 PNG 压到原来的 1/9。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit, urlunsplit

import anyio

if TYPE_CHECKING:
    from typing import Self

    from curl_cffi.requests import Session

logger = logging.getLogger(__name__)

HTTP_OK = 200
HTTP_NOT_MODIFIED = 304
HTTP_BLOCKED = 567
HTTP_SERVER_ERROR = 500

SITE = "https://www.gamekee.com"
#: api-cdn 只认根路径 Referer（实测带 /zsca2/ 会被 567 拦）
SITE_REFERER = SITE + "/"
API_CDN = "https://api-cdn.gamekee.com"
DEFAULT_GAME_ID = 50118
DEFAULT_ALIAS = "zsca2"


class GamekeeError(RuntimeError):
    """GameKee 请求失败（重试耗尽或状态码异常）。"""


@dataclass(frozen=True, slots=True)
class DatasetFetch:
    """总表响应；304 时 ``body`` 为 None。"""

    url: str
    status: int
    etag: str | None
    body: bytes | None


def absolute_url(url: str) -> str:
    """把 ``//cdnimg-v2...`` 之类的协议相对地址补成 https。"""
    if url.startswith("//"):
        return "https:" + url
    return url


def webp_url(url: str) -> str:
    """在 OSS 图片地址后追加转 webp 的处理参数（不带参数等于原图）。"""
    parts = urlsplit(absolute_url(url))
    query = parts.query
    extra = "x-oss-process=image/format,webp"
    query = f"{query}&{extra}" if query else extra
    return urlunsplit(parts._replace(query=query))


class GamekeeClient:
    """带限速与重试的异步客户端（同步 Session + 线程池）。"""

    def __init__(  # noqa: PLR0913 - 客户端参数都是独立开关
        self,
        alias: str = DEFAULT_ALIAS,
        *,
        min_interval: float = 1.0,
        timeout: float = 30.0,
        retries: int = 3,
        impersonate: str = "chrome",
        session: Session | None = None,
    ) -> None:
        self._alias = alias
        self._min_interval = min_interval
        self._timeout = timeout
        self._retries = retries
        self._impersonate = impersonate
        self._session = session
        self._last_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def alias(self) -> str:
        """游戏别名（请求头 ``game-alias`` 的值）。"""
        return self._alias

    # -- 基础设施 -------------------------------------------------------
    def _get_session(self) -> Session:
        if self._session is None:
            from curl_cffi.requests import Session

            self._session = Session(impersonate=self._impersonate)
        return self._session

    async def _throttle(self) -> None:
        async with self._lock:
            wait = self._min_interval - (time.monotonic() - self._last_at)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_at = time.monotonic()

    async def _request(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> Any:
        session = self._get_session()
        last_error: Exception | None = None
        for attempt in range(1, self._retries + 1):
            await self._throttle()
            try:
                response = await anyio.to_thread.run_sync(
                    lambda: session.get(
                        url, headers=headers or {}, timeout=self._timeout
                    )
                )
            except Exception as exc:  # noqa: BLE001 - curl_cffi 异常类型不统一
                last_error = exc
                logger.warning("gamekee 请求异常（第 %d 次）：%s", attempt, exc)
                await asyncio.sleep(attempt * 1.5)
                continue
            if response.status_code >= HTTP_SERVER_ERROR:
                last_error = GamekeeError(f"HTTP {response.status_code}")
                logger.warning(
                    "gamekee HTTP %d（第 %d 次）", response.status_code, attempt
                )
                await asyncio.sleep(attempt * 2.0)
                continue
            if response.status_code == HTTP_BLOCKED:
                msg = f"被拦截（HTTP 567）：{url}"
                raise GamekeeError(msg)
            return response
        msg = f"请求失败：{url}"
        raise GamekeeError(msg) from last_error

    # -- 具体接口 -------------------------------------------------------
    async def roster_json_url(self) -> str:
        """问 GameKee 要某游戏的角色总表地址。"""
        url = f"{SITE}/v1/bdRoster/query-role-list-json"
        headers = {
            "game-alias": self._alias,
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{SITE}/{self._alias}/",
            "Accept": "application/json, text/plain, */*",
        }
        response = await self._request(url, headers=headers)
        doc = response.json()
        data = doc.get("data") if isinstance(doc, dict) else None
        json_url = (data or {}).get("json_url") if isinstance(data, dict) else None
        if not isinstance(json_url, str) or not json_url:
            msg = "roster 接口没有返回 json_url"
            raise GamekeeError(msg)
        return absolute_url(json_url)

    async def fetch_dataset(self, url: str, *, etag: str | None = None) -> DatasetFetch:
        """带 ETag 条件请求总表；没变时 304。"""
        headers = {
            "game-alias": self._alias,
            "Referer": SITE_REFERER,
            "Origin": SITE,
            "Accept": "application/json, text/plain, */*",
        }
        if etag:
            headers["If-None-Match"] = etag
        response = await self._request(url, headers=headers)
        body = None if response.status_code == HTTP_NOT_MODIFIED else response.content
        return DatasetFetch(
            url=url,
            status=response.status_code,
            etag=response.headers.get("ETag"),
            body=body,
        )

    async def fetch_json(self, url: str) -> dict[str, Any]:
        """取一个 JSON 文档（详情页、内容页）。"""
        headers = {
            "Referer": SITE_REFERER,
            "Origin": SITE,
            "Accept": "application/json, text/plain, */*",
        }
        response = await self._request(absolute_url(url), headers=headers)
        doc = response.json()
        if not isinstance(doc, dict):
            msg = f"期望 JSON 对象：{url}"
            raise GamekeeError(msg)
        return doc

    async def fetch_panel(self, content_id: int) -> dict[str, Any]:
        """取某角色内容页上的面板表（HP/ATK 等）。

        内容页返回的是「编辑器块」JSON：``content_cdn`` 指向真正的块数据，
        再取一次才是 139KB 的表格。
        """
        detail = await self.fetch_json(f"{SITE}/v1/content/detail/{content_id}")
        data = detail.get("data") if isinstance(detail.get("data"), dict) else detail
        cdn = data.get("content_cdn") if isinstance(data, dict) else None
        if not isinstance(cdn, str) or not cdn:
            msg = f"内容页 {content_id} 没有 content_cdn"
            raise GamekeeError(msg)
        payload = await self.fetch_json(cdn)
        raw = payload.get("content")
        if isinstance(raw, str):
            import json

            return json.loads(raw)
        return payload

    async def fetch_image(self, url: str) -> bytes:
        """下载图片（转 webp 以省流量）。"""
        headers = {
            "Referer": SITE_REFERER,
            "Origin": SITE,
            "Accept": "image/avif,image/webp,image/png,image/*,*/*;q=0.8",
        }
        response = await self._request(webp_url(url), headers=headers)
        return response.content

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        session = self._session
        if session is not None:
            await anyio.to_thread.run_sync(session.close)
            self._session = None

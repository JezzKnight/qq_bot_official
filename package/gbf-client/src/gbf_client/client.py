"""灰机 GBF wiki 的 HTTP 客户端：指纹伪装、限速、重试、条件请求。

站点前有 Cloudflare，按浏览器 TLS 指纹放行——纯 httpx/curl 会拿到 403 挑战页，
所以这里用 ``curl_cffi`` 的 Chrome 指纹（实测 200，延迟 0.1s 量级）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import anyio

if TYPE_CHECKING:
    from curl_cffi.requests import Session

if TYPE_CHECKING:
    from typing import Self

logger = logging.getLogger(__name__)

WIKI_BASE = "https://gbf.huijiwiki.com"
API_URL = f"{WIKI_BASE}/api.php"
# Referer 必须是 ASCII，中文路径要先编码，否则 curl_cffi 拼头时按 latin-1 编码会炸。
REFERER = f"{WIKI_BASE}/wiki/%E9%A6%96%E9%A1%B5"
BASE_HEADERS = {
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Referer": REFERER,
}

DATA_NAMESPACE = 3500

HTTP_OK = 200
HTTP_NOT_MODIFIED = 304
HTTP_FORBIDDEN = 403
HTTP_SERVER_ERROR = 500
DEFAULT_RC_LIMIT = 500


class GbfError(RuntimeError):
    """wiki 请求失败（重试耗尽或状态码异常）。"""


@dataclass(frozen=True, slots=True)
class RawPage:
    """``action=raw`` 的响应；304 时 body 为 None。"""

    status: int
    body: bytes | None
    last_modified: str | None
    etag: str | None


class GbfClient:
    """带限速与重试的异步客户端（内部用同步 Session + 线程池）。"""

    def __init__(
        self,
        *,
        min_interval: float = 1.5,
        timeout: float = 30.0,
        retries: int = 3,
        impersonate: str = "chrome",
        session: Session | None = None,
    ) -> None:
        self._min_interval = min_interval
        self._timeout = timeout
        self._retries = retries
        self._impersonate = impersonate
        self._session = session
        self._last_at = 0.0
        self._lock = asyncio.Lock()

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
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        session = self._get_session()
        merged = {**BASE_HEADERS, **(headers or {})}
        last_error: Exception | None = None
        for attempt in range(1, self._retries + 1):
            await self._throttle()
            try:
                response = await anyio.to_thread.run_sync(
                    lambda: session.get(
                        url,
                        params=params,
                        headers=merged,
                        timeout=self._timeout,
                    ),
                )
            except Exception as exc:  # noqa: BLE001 - curl_cffi 的 SSL 异常类型不统一
                last_error = exc
                logger.warning("GBF 请求异常（第 %d 次）：%s", attempt, exc)
                await asyncio.sleep(attempt * 1.5)
                continue
            if (
                response.status_code >= HTTP_SERVER_ERROR
                or response.status_code == HTTP_FORBIDDEN
            ):
                last_error = GbfError(f"HTTP {response.status_code}")
                logger.warning(
                    "GBF 请求 HTTP %d（第 %d 次）", response.status_code, attempt
                )
                await asyncio.sleep(attempt * 2.0)
                continue
            return response
        msg = f"请求失败：{url}"
        raise GbfError(msg) from last_error

    # -- 具体接口 -------------------------------------------------------
    async def get_raw(self, page: str, *, last_modified: str | None = None) -> RawPage:
        """取 wikitext；带 If-Modified-Since 时未变返回 304。"""
        url = f"{WIKI_BASE}/index.php?title={quote(page)}&action=raw"
        headers = {"If-Modified-Since": last_modified} if last_modified else {}
        response = await self._request(url, headers=headers)
        status = int(response.status_code)
        return RawPage(
            status=status,
            body=None if status == HTTP_NOT_MODIFIED else response.content,
            last_modified=response.headers.get("last-modified"),
            etag=response.headers.get("etag"),
        )

    async def get_json(self, params: dict[str, Any]) -> dict[str, Any]:
        payload = {**params, "format": "json", "formatversion": "2"}
        response = await self._request(API_URL, params=payload)
        data = response.json()
        if not isinstance(data, dict):
            msg = "API 返回非对象"
            raise GbfError(msg)
        return data

    async def recent_changes(
        self,
        *,
        since: str | None = None,
        limit: int = DEFAULT_RC_LIMIT,
    ) -> list[dict[str, Any]]:
        """Data 命名空间的最近更改；``since`` 用 ISO 时间戳。"""
        params: dict[str, Any] = {
            "action": "query",
            "list": "recentchanges",
            "rcnamespace": DATA_NAMESPACE,
            "rcprop": "title|timestamp|user",
            "rclimit": limit,
        }
        if since:
            params.update({"rcdir": "newer", "rcstart": since})
        data = await self.get_json(params)
        changes = data.get("query", {}).get("recentchanges", [])
        return [c for c in changes if isinstance(c, dict)]

    async def all_images(
        self,
        *,
        prefix: str = "M_",
        start: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """按文件名枚举图片；返回 (本页条目, 下一页起点)。"""
        params: dict[str, Any] = {
            "action": "query",
            "list": "allimages",
            "aiprefix": prefix,
            "aiprop": "url|timestamp|size",
            "ailimit": limit,
        }
        if start:
            # allimages 的参数名是 aifrom（按文件名排序），不是 aistart。
            params["aifrom"] = start
        data = await self.get_json(params)
        images = data.get("query", {}).get("allimages", [])
        items = [i for i in images if isinstance(i, dict)]
        if len(items) < limit:
            return items, None
        return items, str(items[-1].get("name", "")) or None

    async def download_image(self, url: str) -> bytes:
        """CDN 图片：不需要 wiki 的 Referer，直接取。"""
        session = self._get_session()
        response = await anyio.to_thread.run_sync(
            lambda: session.get(url, timeout=self._timeout),
        )
        if response.status_code != HTTP_OK:
            msg = f"图片下载失败 HTTP {response.status_code}: {url}"
            raise GbfError(msg)
        return response.content

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._session is not None:
            await anyio.to_thread.run_sync(self._session.close)
            self._session = None

"""灰机 wiki 的 HTTP 客户端：指纹伪装、限速、重试、条件请求。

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

from huijiwiki.config import DATA_NAMESPACE

if TYPE_CHECKING:
    from typing import Self

    from curl_cffi.requests import Session

    from huijiwiki.adapter import GameSpec

logger = logging.getLogger(__name__)

HTTP_OK = 200
HTTP_NOT_MODIFIED = 304
HTTP_FORBIDDEN = 403
HTTP_SERVER_ERROR = 500
DEFAULT_RC_LIMIT = 500

# Referer 必须是 ASCII，中文路径要先编码，否则 curl_cffi 拼头时按 latin-1 编码会炸。
BASE_PATH = "/wiki/%E9%A6%96%E9%A1%B5"


class WikiError(RuntimeError):
    """wiki 请求失败（重试耗尽或状态码异常）。"""


@dataclass(frozen=True, slots=True)
class RawPage:
    """``action=raw`` 的响应；304 时 body 为 None。"""

    status: int
    body: bytes | None
    last_modified: str | None
    etag: str | None


@dataclass(frozen=True, slots=True)
class ParsedPage:
    """``action=parse`` 的结果：渲染后的 HTML + 版本号。"""

    page: str
    html: str
    revid: int


class WikiClient:
    """带限速与重试的异步客户端（内部用同步 Session + 线程池）。

    ``spec.host`` 是具体游戏的子域，例如 ``https://gbf.huijiwiki.com``。
    """

    def __init__(  # noqa: PLR0913 - 客户端参数都是独立开关
        self,
        spec: GameSpec,
        *,
        min_interval: float = 1.5,
        timeout: float = 30.0,
        retries: int = 3,
        impersonate: str = "chrome",
        session: Session | None = None,
    ) -> None:
        self._host = spec.host.rstrip("/")
        self._api = f"{self._host}/api.php"
        self._referer = self._host + BASE_PATH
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

            # 不读环境代理：构建机上的代理一断，整轮抓取都会跟着崩；站点直连即可。
            try:
                self._session = Session(impersonate=self._impersonate, trust_env=False)
            except TypeError:  # 旧版 curl_cffi 没有 trust_env 参数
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
        merged = {"Accept-Language": "zh-CN,zh;q=0.9", "Referer": self._referer}
        if headers:
            merged.update(headers)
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
                    )
                )
            except Exception as exc:  # noqa: BLE001 - curl_cffi 的 SSL 异常类型不统一
                last_error = exc
                logger.warning("wiki 请求异常（第 %d 次）：%s", attempt, exc)
                await asyncio.sleep(attempt * 1.5)
                continue
            if response.status_code >= HTTP_SERVER_ERROR:
                last_error = WikiError(f"HTTP {response.status_code}")
                logger.warning(
                    "wiki 请求 HTTP %d（第 %d 次）", response.status_code, attempt
                )
                await asyncio.sleep(attempt * 2.0)
                continue
            return response
        msg = f"请求失败：{url}"
        raise WikiError(msg) from last_error

    async def get_json(self, params: dict[str, Any]) -> dict[str, Any]:
        response = await self._request(self._api, params=params)
        return response.json()

    # -- 具体接口 -------------------------------------------------------
    async def get_raw(self, page: str, *, last_modified: str | None = None) -> RawPage:
        """取 wikitext；带 If-Modified-Since 时未变返回 304。"""
        url = f"{self._host}/index.php?title={quote(page)}&action=raw"
        headers = {"If-Modified-Since": last_modified} if last_modified else {}
        response = await self._request(url, headers=headers)
        body = None if response.status_code == HTTP_NOT_MODIFIED else response.content
        return RawPage(
            status=response.status_code,
            body=body,
            last_modified=response.headers.get("Last-Modified"),
            etag=response.headers.get("ETag"),
        )

    async def get_page_content(self, page: str) -> str:
        """用 api.php 取页面正文（``action=raw`` 偶发返回空 body 时的兜底）。"""
        query = {
            "action": "query",
            "format": "json",
            "formatversion": "2",
            "prop": "revisions",
            "rvslots": "main",
            "rvprop": "content",
            "titles": page,
        }
        doc = await self.get_json(query)
        pages = doc.get("query", {}).get("pages") or []
        if not pages:
            msg = f"{page} 不存在"
            raise WikiError(msg)
        revisions = pages[0].get("revisions") or []
        if not revisions:
            msg = f"{page} 没有正文"
            raise WikiError(msg)
        return str(revisions[0]["slots"]["main"]["content"])

    async def parse_page(self, page: str) -> ParsedPage:
        """取服务端渲染后的 HTML（中文描述、图标、CD 都已渲染好）。"""
        doc = await self.get_json(
            {
                "action": "parse",
                "page": page,
                "prop": "text|revid",
                "format": "json",
                "formatversion": "2",
            }
        )
        if "error" in doc:
            code = str((doc.get("error") or {}).get("code", "unknown"))
            msg = f"{page} 解析失败：{code}"
            raise WikiError(msg)
        parsed = doc.get("parse") or {}
        return ParsedPage(
            page=page,
            html=str(parsed.get("text", "")),
            revid=int(parsed.get("revid") or 0),
        )

    async def recent_changes(
        self,
        *,
        since: str | None = None,
        namespace: int = DATA_NAMESPACE,
        limit: int = DEFAULT_RC_LIMIT,
    ) -> list[dict[str, Any]]:
        """Data 命名空间的最近更改；``since`` 用 ISO 时间戳。"""
        params: dict[str, Any] = {
            "action": "query",
            "list": "recentchanges",
            "rcnamespace": namespace,
            "rcdir": "newer",
            "rclimit": min(limit, 500),
            "format": "json",
            "formatversion": 2,
        }
        if since:
            params["rcstart"] = since
        doc = await self.get_json(params)
        changes = (doc.get("query") or {}).get("recentchanges") or []
        return [item for item in changes if isinstance(item, dict)]

    async def all_images(
        self,
        *,
        prefix: str,
        start: str | None = None,
        limit: int = 50,
    ) -> tuple[list[dict[str, Any]], str | None]:
        """按文件名枚举图片；返回 (本页条目, 下一页起点)。"""
        params: dict[str, Any] = {
            "action": "query",
            "list": "allimages",
            "aiprefix": prefix,
            "ailimit": min(limit, 500),
            "aiprop": "url|size|timestamp",
            "format": "json",
            "formatversion": 2,
        }
        if start:
            # allimages 的参数名是 aifrom（按文件名排序），不是 aistart。
            params["aifrom"] = start
        doc = await self.get_json(params)
        images = (doc.get("query") or {}).get("allimages") or []
        items = [item for item in images if isinstance(item, dict)]
        cont = ((doc.get("continue") or {}).get("aicontinue")) or None
        return items, cont

    async def download_image(self, url: str) -> bytes:
        """CDN 图片：不需要 wiki 的 Referer，直接取。"""
        response = await self._request(url)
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

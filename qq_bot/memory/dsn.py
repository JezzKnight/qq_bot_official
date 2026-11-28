"""数据库连接串：一行 ``DATABASE_URL`` 自动解析出 user/password/host/port/db。

只接受 URI 形式（``postgresql://user:password@host:5432/db``），异步驱动
asyncpg 也用它。密码里的 ``@`` / ``/`` / 空格等特殊字符必须 URL 编码；
``parse_database_url`` 会解码，``DatabaseUrl.render`` 重建时会重新编码。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

ENV_DATABASE_URL = "DATABASE_URL"
DEFAULT_PORT = 5432
_SCHEMES = frozenset({"postgres", "postgresql"})


class DatabaseUrlError(Exception):
    """DATABASE_URL 缺失或格式非法。"""


@dataclass(frozen=True)
class DatabaseUrl:
    """拆开后的连接参数；``render()`` 可换库名后重新拼回 URI。"""

    user: str
    password: str
    host: str
    port: int
    database: str
    query: str = ""

    def render(self, *, database: str | None = None) -> str:
        """重建连接串；``database`` 不传时用解析出的库名。"""
        db = database or self.database
        host = f"[{self.host}]" if ":" in self.host else self.host
        auth = ""
        if self.user:
            auth = quote(self.user, safe="")
            if self.password:
                auth += f":{quote(self.password, safe='')}"
            auth += "@"
        suffix = f"?{self.query}" if self.query else ""
        return f"postgresql://{auth}{host}:{self.port}/{quote(db, safe='')}{suffix}"


def parse_database_url(raw: str) -> DatabaseUrl:
    """解析 DATABASE_URL；scheme 只允许 postgres/postgresql。"""
    value = (raw or "").strip()
    if not value:
        msg = f"{ENV_DATABASE_URL} 为空"
        raise DatabaseUrlError(msg)
    parts = urlsplit(value)
    if parts.scheme not in _SCHEMES:
        msg = f"{ENV_DATABASE_URL} 必须以 postgresql:// 或 postgres:// 开头: {value!r}"
        raise DatabaseUrlError(msg)
    if not parts.hostname:
        msg = f"{ENV_DATABASE_URL} 缺少主机名: {value!r}"
        raise DatabaseUrlError(msg)
    database = unquote(parts.path.lstrip("/"))
    if not database:
        msg = f"{ENV_DATABASE_URL} 缺少库名: {value!r}"
        raise DatabaseUrlError(msg)
    try:
        port = parts.port or DEFAULT_PORT
    except ValueError as exc:
        msg = f"{ENV_DATABASE_URL} 的端口非法: {value!r}"
        raise DatabaseUrlError(msg) from exc
    return DatabaseUrl(
        user=unquote(parts.username or ""),
        password=unquote(parts.password or ""),
        host=parts.hostname,
        port=port,
        database=database,
        query=parts.query,
    )


def database_url() -> str:
    """读取并校验 ``DATABASE_URL``。"""
    raw = os.getenv(ENV_DATABASE_URL, "")
    parse_database_url(raw)  # 只做校验，保留用户原始写法
    return raw.strip()


def database_url_for(database: str) -> str:
    """把 DATABASE_URL 里的库名换成 ``database``（维护库/测试库用）。"""
    return parse_database_url(database_url()).render(database=database)

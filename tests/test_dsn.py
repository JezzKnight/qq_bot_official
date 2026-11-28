"""DATABASE_URL 解析：一行连接串拆成 host/port/user/password/db。"""

from __future__ import annotations

from urllib.parse import quote

import pytest

from qq_bot.memory.dsn import (
    DatabaseUrl,
    DatabaseUrlError,
    database_url,
    database_url_for,
    parse_database_url,
)


def test_parse_full_url() -> None:
    raw = "postgresql://u:p%40ss@db:5433/qq?sslmode=require"
    assert parse_database_url(raw) == DatabaseUrl(
        user="u",
        password="p@ss",
        host="db",
        port=5433,
        database="qq",
        query="sslmode=require",
    )
    assert parse_database_url(raw).render() == raw


def test_parse_defaults_port_to_5432() -> None:
    parts = parse_database_url("postgresql://u:p@127.0.0.1/qq_bot")
    assert parts.port == 5432
    assert parts.render() == "postgresql://u:p@127.0.0.1:5432/qq_bot"


def test_special_chars_roundtrip() -> None:
    password = "p@ss:/ #中"
    raw = f"postgresql://u:{quote(password, safe='')}@127.0.0.1:5432/qq"
    parts = parse_database_url(raw)
    assert parts.password == password
    assert parse_database_url(parts.render()).password == password


def test_render_replaces_database_keeps_credentials() -> None:
    parts = parse_database_url("postgresql://u:p%40ss@db:5433/qq")
    assert parts.render(database="postgres") == "postgresql://u:p%40ss@db:5433/postgres"


def test_render_ipv6_host() -> None:
    parts = parse_database_url("postgresql://u:p@[::1]:5432/qq")
    assert parts.host == "::1"
    assert parts.render() == "postgresql://u:p@[::1]:5432/qq"


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "mysql://u:p@db/qq",
        "postgresql:///qq",
        "postgresql://u:p@db",
        "postgresql://u:p@db:abc/qq",
    ],
)
def test_invalid_urls_raise(raw: str) -> None:
    with pytest.raises(DatabaseUrlError):
        parse_database_url(raw)


def test_database_url_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://u:p@db/qq")
    assert database_url() == "postgres://u:p@db/qq"


def test_database_url_requires_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(DatabaseUrlError):
        database_url()


def test_database_url_for_swaps_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@db/qq")
    assert database_url_for("qq_bot_test") == "postgresql://u:p@db:5432/qq_bot_test"

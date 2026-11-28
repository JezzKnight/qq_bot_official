"""init_db 脚本的纯函数：标识符校验与 DATABASE_URL 解析。"""

from __future__ import annotations

import pytest

from qq_bot.memory.dsn import DatabaseUrlError
from scripts.init_db import _ident, _parse_target


def test_ident_quotes_normal_name() -> None:
    assert _ident("qq_bot_official") == '"qq_bot_official"'


def test_ident_rejects_injection() -> None:
    with pytest.raises(ValueError):
        _ident('x"; DROP DATABASE postgres; --')


def test_ident_rejects_leading_digit() -> None:
    with pytest.raises(ValueError):
        _ident("9bot")


def test_parse_target_uses_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p%40ss@db:5433/qq")
    target = _parse_target()
    assert target.user == "u"
    assert target.password == "p@ss"
    assert target.host == "db"
    assert target.port == 5433
    assert target.database == "qq"
    assert (
        target.render(database="postgres") == "postgresql://u:p%40ss@db:5433/postgres"
    )


def test_parse_target_rejects_missing_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(DatabaseUrlError):
        _parse_target()

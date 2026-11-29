"""日志配置：分目录、保留期清理、幂等。"""

from __future__ import annotations

import logging
import os
import sys
import time
from typing import TYPE_CHECKING

from qq_bot import logging_config

if TYPE_CHECKING:
    import pytest


def _prepare(tmp_path, monkeypatch) -> tuple[object, object]:
    """设置日志环境并返回需要还原的 stdout/stderr。"""
    monkeypatch.setenv("LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("LOG_RETENTION_DAYS", "7")
    logging_config._state["initialized"] = False
    return sys.stdout, sys.stderr


def _restore(saved: tuple[object, object]) -> None:
    logging_config._state["initialized"] = False
    sys.stdout, sys.stderr = saved[0], saved[1]


def test_init_creates_category_dirs_and_writes(tmp_path, monkeypatch) -> None:
    saved = _prepare(tmp_path, monkeypatch)
    try:
        logging_config.init_logging()
        run_dir = tmp_path / "logs" / "run"
        error_dir = tmp_path / "logs" / "error"
        assert run_dir.is_dir() and error_dir.is_dir()

        logging.getLogger("test.logger").info("hello")
        time.sleep(0.3)  # enqueue=True，等后台线程落盘
        logs = list(run_dir.glob("*.log"))
        assert logs, "run 目录应有当天的日志文件"
        assert "hello" in logs[0].read_text(encoding="utf-8")
    finally:
        _restore(saved)


def test_init_is_idempotent(tmp_path, monkeypatch) -> None:
    saved = _prepare(tmp_path, monkeypatch)
    try:
        logging_config.init_logging()
        logging_config.init_logging()
        assert len(logging_config._state["sinks"]) == 2
    finally:
        _restore(saved)


def test_purge_expired_removes_only_old(tmp_path, monkeypatch) -> None:
    saved = _prepare(tmp_path, monkeypatch)
    try:
        run_dir = tmp_path / "logs" / "run"
        run_dir.mkdir(parents=True)
        old = run_dir / "bot-2000-01-01.log"
        fresh = run_dir / "bot-2999-01-01.log"
        old.write_text("old", encoding="utf-8")
        fresh.write_text("fresh", encoding="utf-8")
        ten_days_ago = time.time() - 10 * 86400
        os.utime(old, (ten_days_ago, ten_days_ago))

        logging_config.init_logging()

        assert not old.exists()
        assert fresh.exists()
    finally:
        _restore(saved)


def test_retention_days_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_RETENTION_DAYS", "abc")
    assert logging_config._retention_days() == 30
    monkeypatch.setenv("LOG_RETENTION_DAYS", "0")
    assert logging_config._retention_days() == 30
    monkeypatch.setenv("LOG_RETENTION_DAYS", "3")
    assert logging_config._retention_days() == 3


def test_purge_expired_ignores_missing_dir(tmp_path) -> None:
    assert logging_config.purge_expired(tmp_path / "nope", days=7) == []

"""GBF 自动刷新服务的环境变量开关。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

from huijiwiki import BuildLayout, get_game

from qq_bot.services import gbf_config, gbf_refresh


def test_enabled_default_true(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GBF_REFRESH_ENABLED", raising=False)
    assert gbf_refresh.refresh_enabled() is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("false", "off"), ("0", "off"), ("on", "on")],
)
def test_enabled_parsing(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: str
) -> None:
    monkeypatch.setenv("GBF_REFRESH_ENABLED", raw)
    assert gbf_refresh.refresh_enabled() is (expected == "on")


def test_interval_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GBF_REFRESH_INTERVAL_HOURS", raising=False)
    assert gbf_refresh.refresh_interval_hours() == 6.0
    monkeypatch.setenv("GBF_REFRESH_INTERVAL_HOURS", "abc")
    assert gbf_refresh.refresh_interval_hours() == 6.0
    monkeypatch.setenv("GBF_REFRESH_INTERVAL_HOURS", "-1")
    assert gbf_refresh.refresh_interval_hours() == 6.0
    monkeypatch.setenv("GBF_REFRESH_INTERVAL_HOURS", "1.5")
    assert gbf_refresh.refresh_interval_hours() == 1.5


def test_data_dir_default_and_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("GBF_DATA_DIR", raising=False)
    assert gbf_refresh.gbf_data_dir().name == "gbf"
    monkeypatch.setenv("GBF_DATA_DIR", str(tmp_path / "x"))
    assert gbf_refresh.gbf_data_dir() == tmp_path / "x"


async def test_refresh_skips_uninitialised_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("GBF_DATA_DIR", str(tmp_path / "empty"))
    assert await gbf_refresh.refresh_and_load() is None


async def test_start_and_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GBF_REFRESH_ENABLED", "false")
    gbf_refresh.start_gbf_refresh()
    assert gbf_refresh._state.task is None

    monkeypatch.setenv("GBF_REFRESH_ENABLED", "true")
    monkeypatch.setenv("GBF_DATA_DIR", "/nonexistent-gbf")
    gbf_refresh.start_gbf_refresh()
    assert gbf_refresh._state.task is not None
    gbf_refresh.stop_gbf_refresh()
    assert gbf_refresh._state.task is None


def test_open_store_disabled_by_default(tmp_path: Path) -> None:
    config = gbf_config.GbfConfig()
    layout = BuildLayout(root=tmp_path / "gbf", spec=get_game("gbf"))
    assert gbf_refresh._open_store(config, layout) is None


def test_open_store_builds_s3_store(tmp_path: Path) -> None:
    config = gbf_config.GbfConfig(
        storage_backend="s3",
        s3_endpoint="http://127.0.0.1:9000",
        s3_bucket="game",
        s3_region="us-east-1",
        s3_prefix="gbf",
    )
    layout = BuildLayout(root=tmp_path / "gbf", spec=get_game("gbf"))
    store = gbf_refresh._open_store(config, layout)
    assert store is not None

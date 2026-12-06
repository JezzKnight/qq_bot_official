"""GBF 刷新配置：yaml 优先级与环境变量覆盖。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from qq_bot.services import gbf_config
from qq_bot.services.gbf_config import GbfConfigError, load_gbf_config

if TYPE_CHECKING:
    from pathlib import Path


def _write(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_when_file_missing(tmp_path: Path) -> None:
    cfg = load_gbf_config(tmp_path / "nope.yaml")
    assert cfg.enabled is True
    assert cfg.interval_hours == 6.0
    assert cfg.data_dir.name == "gbf"


def test_yaml_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GBF_REFRESH_ENABLED", raising=False)
    monkeypatch.delenv("GBF_REFRESH_INTERVAL_HOURS", raising=False)
    monkeypatch.delenv("GBF_DATA_DIR", raising=False)
    path = _write(
        tmp_path / "gbf.yaml",
        "refresh:\n  enabled: false\n  interval_hours: 0.5\n  data_dir: some/dir\n",
    )
    cfg = load_gbf_config(path)
    assert cfg.enabled is False
    assert cfg.interval_hours == 0.5
    assert cfg.data_dir.is_absolute()
    assert cfg.data_dir.parts[-2:] == ("some", "dir")


def test_env_overrides_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write(
        tmp_path / "gbf.yaml",
        "refresh:\n  interval_hours: 6\n  data_dir: data/gbf\n",
    )
    monkeypatch.setenv("GBF_REFRESH_INTERVAL_HOURS", "2.5")
    monkeypatch.setenv("GBF_REFRESH_ENABLED", "false")
    monkeypatch.setenv("GBF_DATA_DIR", str(tmp_path / "custom"))
    cfg = load_gbf_config(path)
    assert cfg.interval_hours == 2.5
    assert cfg.enabled is False
    assert cfg.data_dir == tmp_path / "custom"


@pytest.mark.parametrize("raw", ["0", "-3"])
def test_bad_interval_rejected(tmp_path: Path, raw: str) -> None:
    path = _write(tmp_path / "gbf.yaml", f"refresh:\n  interval_hours: {raw}\n")
    with pytest.raises(GbfConfigError):
        load_gbf_config(path)


def test_bad_interval_from_env_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(tmp_path / "gbf.yaml", "refresh:\n  interval_hours: 4\n")
    monkeypatch.setenv("GBF_REFRESH_INTERVAL_HOURS", "abc")
    assert load_gbf_config(path).interval_hours == 4.0


def test_yaml_top_level_must_be_mapping(tmp_path: Path) -> None:
    path = _write(tmp_path / "gbf.yaml", "- a\n- b\n")
    with pytest.raises(GbfConfigError):
        load_gbf_config(path)


def test_storage_s3_parsed(tmp_path: Path) -> None:
    path = tmp_path / "gbf.yaml"
    path.write_text(
        "storage:\n"
        "  backend: s3\n"
        "  s3:\n"
        "    endpoint: http://127.0.0.1:9000\n"
        "    bucket: game\n"
        "    region: us-east-1\n"
        "    prefix: gbf\n",
        encoding="utf-8",
    )
    config = gbf_config.load_gbf_config(path)
    assert config.storage_enabled is True
    assert config.storage_backend == "s3"
    assert config.s3_endpoint == "http://127.0.0.1:9000"
    assert config.s3_bucket == "game"
    assert config.s3_prefix == "gbf"


def test_unknown_storage_backend_rejected(tmp_path: Path) -> None:
    path = tmp_path / "gbf.yaml"
    path.write_text("storage:\n  backend: ftp\n", encoding="utf-8")
    with pytest.raises(gbf_config.GbfConfigError, match=r"storage\.backend"):
        gbf_config.load_gbf_config(path)


def test_agent_defaults_when_missing(tmp_path: Path) -> None:
    cfg = load_gbf_config(tmp_path / "nope.yaml")
    assert cfg.agent_enabled is True
    assert cfg.agent_model == ""
    assert cfg.agent_max_rounds == 4


def test_agent_yaml_and_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write(
        tmp_path / "gbf.yaml",
        "agent:\n  enabled: false\n  model: ocg-glm-5.3-flash\n  max_rounds: 3\n",
    )
    monkeypatch.setenv("GBF_AGENT_ENABLED", "true")
    monkeypatch.setenv("GBF_AGENT_MODEL", "oc-deepseek-v41-flash")
    monkeypatch.setenv("GBF_AGENT_MAX_ROUNDS", "5")

    cfg = load_gbf_config(path)
    assert cfg.agent_enabled is True
    assert cfg.agent_model == "oc-deepseek-v41-flash"
    assert cfg.agent_max_rounds == 5


def test_agent_bad_max_rounds_rejected(tmp_path: Path) -> None:
    path = _write(tmp_path / "gbf.yaml", "agent:\n  max_rounds: 0\n")
    with pytest.raises(gbf_config.GbfConfigError, match=r"agent\.max_rounds"):
        load_gbf_config(path)

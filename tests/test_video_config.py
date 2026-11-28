"""video.yaml 的解析与 VIDEO_UNDERSTANDING_ENABLED 开关。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

from qq_bot.video.config import VideoConfigError, load_video_config

SAMPLE = """\
background:
  enabled: false
limits:
  max_duration_sec: 900
  max_file_mb: 128
  max_frames: 12
  subtitle_chars: 2000
frames:
  width: 640
  scene_threshold: 5
timeouts:
  download_sec: 300
  ytdlp_sec: 400
  job_sec: 500
vision:
  model: glm-4v
binaries:
  ffmpeg: ""
  ffprobe: ""
  ytdlp: ""
cookies:
  ytdlp_file: /tmp/cookies.txt
"""


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "video.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_loads_yaml_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIDEO_UNDERSTANDING_ENABLED", raising=False)
    monkeypatch.delenv("BILIBILI_COOKIE", raising=False)
    cfg = load_video_config(_write(tmp_path, SAMPLE))
    assert cfg.enabled is True
    assert cfg.background_enabled is False
    assert cfg.max_duration == 900
    assert cfg.max_frames == 12
    assert cfg.max_bytes == 128 * 1024 * 1024
    assert cfg.frame_width == 640
    assert cfg.scene_threshold == pytest.approx(5)
    assert cfg.max_subtitle_chars == 2000
    assert cfg.vision_model == "glm-4v"
    assert cfg.ytdlp_cookies == "/tmp/cookies.txt"
    assert cfg.download_timeout == pytest.approx(300)
    assert cfg.ytdlp_timeout == pytest.approx(400)
    assert cfg.job_timeout == pytest.approx(500)


def test_switch_off_disables_feature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VIDEO_UNDERSTANDING_ENABLED", "false")
    cfg = load_video_config(_write(tmp_path, "background:\n  enabled: true\n"))
    assert cfg.enabled is False
    assert cfg.background_enabled is True


@pytest.mark.parametrize("value", ["true", "1", "yes", "on", "TRUE"])
def test_switch_on_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("VIDEO_UNDERSTANDING_ENABLED", value)
    cfg = load_video_config(_write(tmp_path, ""))
    assert cfg.enabled is True


def test_missing_file_returns_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VIDEO_UNDERSTANDING_ENABLED", raising=False)
    cfg = load_video_config(tmp_path / "nope.yaml")
    assert cfg.enabled is True
    assert cfg.background_enabled is True
    assert cfg.max_duration == 600
    assert cfg.max_frames == 8
    assert cfg.max_bytes == 160 * 1024 * 1024
    assert cfg.frame_width == 768


def test_invalid_switch_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VIDEO_UNDERSTANDING_ENABLED", "maybe")
    with pytest.raises(VideoConfigError):
        load_video_config(_write(tmp_path, ""))


def test_section_must_be_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("VIDEO_UNDERSTANDING_ENABLED", raising=False)
    with pytest.raises(VideoConfigError):
        load_video_config(_write(tmp_path, "limits: [1, 2]\n"))


def test_bad_type_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIDEO_UNDERSTANDING_ENABLED", raising=False)
    with pytest.raises(VideoConfigError):
        load_video_config(_write(tmp_path, "limits:\n  max_frames: 很多\n"))


def test_cookie_comes_from_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BILIBILI_COOKIE", "SESSDATA=abc")
    cfg = load_video_config(_write(tmp_path, ""))
    assert cfg.bilibili_cookie == "SESSDATA=abc"


def test_numeric_clamps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIDEO_UNDERSTANDING_ENABLED", raising=False)
    body = """\
limits:
  max_frames: 1
  max_file_mb: 0
  subtitle_chars: 10
frames:
  width: 100
"""
    cfg = load_video_config(_write(tmp_path, body))
    assert cfg.max_frames == 3
    assert cfg.max_bytes == 1024 * 1024
    assert cfg.max_subtitle_chars == 1000
    assert cfg.frame_width == 320

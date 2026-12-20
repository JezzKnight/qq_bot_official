"""视频理解配置：读 ``config/video.yaml``。

总开关放在 ``.env`` 的 ``VIDEO_UNDERSTANDING_ENABLED``：

- ``true``：暴露 ``watch_video`` 工具，并按 yaml 的 ``background.enabled``
  选择后台任务或阻塞式分析；
- ``false``：完全不解析视频，也不再向主模型暴露视频工具。

其余参数（上限、抽帧、超时、模型、二进制路径、cookies 文件）都在 yaml 里，
改完重启进程生效。B 站登录 Cookie 属于凭据，仍由 ``.env`` 的
``BILIBILI_COOKIE`` 提供。
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_FILE = Path("config") / "video.yaml"
ENV_CONFIG_PATH = "VIDEO_CONFIG"
ENV_ENABLED = "VIDEO_UNDERSTANDING_ENABLED"

_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})

logger = logging.getLogger(__name__)


class VideoConfigError(Exception):
    """video.yaml 缺失或格式非法。"""


def _default_binary(name: str) -> str:
    """优先 PATH；uv 装进 .venv/bin 的 yt-dlp 不在 PATH 时也能找到。"""
    found = shutil.which(name)
    if found:
        return found
    candidate = Path(sys.executable).with_name(name)
    return str(candidate) if candidate.exists() else name


@dataclass(frozen=True)
class VideoConfig:
    """视频下载、抽帧与分析参数。"""

    enabled: bool = True
    background_enabled: bool = True
    max_duration: int = 600
    max_frames: int = 8
    max_bytes: int = 160 * 1024 * 1024
    max_image_bytes: int = 32 * 1024 * 1024
    frame_width: int = 768
    scene_threshold: float = 10.0
    max_subtitle_chars: int = 6_000
    animation_default_frames: int = 4
    animation_max_frames: int = 8
    vision_model: str = ""
    vision_concurrency: int = 2
    ffmpeg: str = "ffmpeg"
    ffprobe: str = "ffprobe"
    ytdlp: str = "yt-dlp"
    bilibili_cookie: str = ""
    ytdlp_cookies: str = ""
    download_timeout: float = 180.0
    ytdlp_timeout: float = 240.0
    job_timeout: float = 1800.0
    image_wait_timeout: float = 25.0


def _env_enabled() -> bool:
    raw = os.getenv(ENV_ENABLED, "").strip().lower()
    if not raw:
        return True
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    msg = f"{ENV_ENABLED} 必须是布尔值（true/false）: {raw!r}"
    raise VideoConfigError(msg)


def _resolve_path(path: str | Path | None) -> Path:
    raw = str(path or os.getenv(ENV_CONFIG_PATH, DEFAULT_CONFIG_FILE)).strip()
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_absolute() else _REPO_ROOT / candidate


def _section(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key) or {}
    if not isinstance(value, dict):
        msg = f"config/video.yaml 的 {key} 必须是映射（mapping）"
        raise VideoConfigError(msg)
    return value


def _as_int(section: dict[str, Any], key: str, default: int) -> int:
    value = section.get(key, default)
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        msg = f"config/video.yaml 的 {key} 必须是整数: {value!r}"
        raise VideoConfigError(msg) from exc


def _as_float(section: dict[str, Any], key: str, default: float) -> float:
    value = section.get(key, default)
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        msg = f"config/video.yaml 的 {key} 必须是数字: {value!r}"
        raise VideoConfigError(msg) from exc


def _positive_int(section: dict[str, Any], key: str, default: int) -> int:
    value = _as_int(section, key, default)
    if value <= 0:
        msg = f"config/video.yaml 的 {key} 必须是正整数: {value!r}"
        raise VideoConfigError(msg)
    return value


def _positive_float(section: dict[str, Any], key: str, default: float) -> float:
    value = _as_float(section, key, default)
    if value <= 0:
        msg = f"config/video.yaml 的 {key} 必须是正数: {value!r}"
        raise VideoConfigError(msg)
    return value


def _as_bool(section: dict[str, Any], key: str, *, default: bool) -> bool:
    value = section.get(key, default)
    if isinstance(value, bool):
        return value
    raw = str(value).strip().lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    msg = f"config/video.yaml 的 {key} 必须是布尔值: {value!r}"
    raise VideoConfigError(msg)


def _as_str(section: dict[str, Any], key: str, default: str) -> str:
    value = section.get(key, default)
    if not isinstance(value, str):
        msg = f"config/video.yaml 的 {key} 必须是字符串: {value!r}"
        raise VideoConfigError(msg)
    return value.strip() or default


def _as_binary(section: dict[str, Any], key: str, name: str) -> str:
    raw = _as_str(section, key, "")
    return raw or _default_binary(name)


def load_video_config(path: str | Path | None = None) -> VideoConfig:
    """读取 video.yaml；文件缺失时返回默认参数（开关仍读环境变量）。"""
    cfg_path = _resolve_path(path)
    enabled = _env_enabled()
    base = VideoConfig()
    bilibili_cookie = os.getenv("BILIBILI_COOKIE", "").strip()
    if not cfg_path.is_file():
        return VideoConfig(
            enabled=enabled,
            bilibili_cookie=bilibili_cookie,
            ffmpeg=_default_binary("ffmpeg"),
            ffprobe=_default_binary("ffprobe"),
            ytdlp=_default_binary("yt-dlp"),
        )
    try:
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        msg = f"config/video.yaml 解析失败: {exc}"
        raise VideoConfigError(msg) from exc
    if not isinstance(data, dict):
        msg = "config/video.yaml 顶层必须是映射（mapping）"
        raise VideoConfigError(msg)

    background = _section(data, "background")
    limits = _section(data, "limits")
    frames = _section(data, "frames")
    timeouts = _section(data, "timeouts")
    vision = _section(data, "vision")
    binaries = _section(data, "binaries")
    cookies = _section(data, "cookies")

    max_image_mb = _positive_int(limits, "max_image_mb", 32)
    animation_default_frames = _positive_int(
        frames, "animation_default_frames", base.animation_default_frames
    )
    animation_max_frames = _positive_int(
        frames, "animation_max_frames", base.animation_max_frames
    )
    if animation_max_frames < animation_default_frames:
        msg = (
            "config/video.yaml 的 animation_max_frames "
            "不能小于 animation_default_frames"
        )
        raise VideoConfigError(msg)
    vision_concurrency = _positive_int(vision, "concurrency", base.vision_concurrency)
    image_wait_timeout = _positive_float(
        timeouts, "image_wait_sec", base.image_wait_timeout
    )

    return VideoConfig(
        enabled=enabled,
        background_enabled=_as_bool(background, "enabled", default=True),
        max_duration=_as_int(limits, "max_duration_sec", base.max_duration),
        max_frames=max(3, _as_int(limits, "max_frames", base.max_frames)),
        max_bytes=max(1, _as_int(limits, "max_file_mb", 160)) * 1024 * 1024,
        max_image_bytes=max_image_mb * 1024 * 1024,
        frame_width=max(320, _as_int(frames, "width", base.frame_width)),
        scene_threshold=_as_float(frames, "scene_threshold", base.scene_threshold),
        max_subtitle_chars=max(
            1000,
            _as_int(limits, "subtitle_chars", base.max_subtitle_chars),
        ),
        animation_default_frames=animation_default_frames,
        animation_max_frames=animation_max_frames,
        vision_model=_as_str(vision, "model", ""),
        vision_concurrency=vision_concurrency,
        ffmpeg=_as_binary(binaries, "ffmpeg", "ffmpeg"),
        ffprobe=_as_binary(binaries, "ffprobe", "ffprobe"),
        ytdlp=_as_binary(binaries, "ytdlp", "yt-dlp"),
        bilibili_cookie=bilibili_cookie,
        ytdlp_cookies=_as_str(cookies, "ytdlp_file", ""),
        download_timeout=_as_float(timeouts, "download_sec", base.download_timeout),
        ytdlp_timeout=_as_float(timeouts, "ytdlp_sec", base.ytdlp_timeout),
        job_timeout=_as_float(timeouts, "job_sec", base.job_timeout),
        image_wait_timeout=image_wait_timeout,
    )


class _State:
    config: VideoConfig | None = None


_state = _State()


def get_video_config() -> VideoConfig:
    if _state.config is None:
        try:
            _state.config = load_video_config()
        except VideoConfigError:
            logger.exception("config/video.yaml 加载失败，退回默认参数")
            _state.config = VideoConfig(enabled=_env_enabled())
    return _state.config


def reload_video_config(path: str | Path | None = None) -> VideoConfig:
    _state.config = load_video_config(path)
    return _state.config

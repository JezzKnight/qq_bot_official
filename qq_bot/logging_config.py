"""运行日志配置：按日志内容分目录写入项目根目录的 ``logs/``。

覆盖所有日志来源：
- NoneBot 框架自身日志（loguru logger）
- 项目内 ``logging.getLogger()`` 的标准库日志（经 LoguruHandler 桥接到 loguru）
- 项目内代码里的 ``print()`` 输出（经 stdout/stderr 拦截转发进 loguru）

目录与文件：
- ``logs/run/bot-YYYY-MM-DD.log``   全量 INFO+ 运行日志（按天轮转）
- ``logs/error/error-YYYY-MM-DD.log`` ERROR+ 错误日志单独一份

保留策略由环境变量控制：
- ``LOG_DIR``                日志根目录，默认 ``<项目根>/logs``
- ``LOG_RETENTION_DAYS``     保留天数，默认 30；启动时删除超期文件，
                             运行中由 loguru 按同一阈值在轮转时清理

``enqueue=True`` 异步落盘、``encoding="utf-8"`` 保证 Windows 下中文不乱码。
"""

import contextlib
import logging
import os
import sys
import time
from pathlib import Path
from typing import Any, TextIO

from nonebot.log import LoguruHandler, logger

# 项目根目录（本模块位于 qq_bot/logging_config.py）
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_RETENTION_DAYS = 30

# 文件日志格式：带完整定位信息，便于事后排查
_FILE_FORMAT = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | "
    "{name}:{function}:{line} | {message}"
)

# 每个分类一个子目录、一个 sink：（子目录名，文件模式，级别）
_CATEGORIES: tuple[tuple[str, str, str], ...] = (
    ("run", "bot-{time:YYYY-MM-DD}.log", "INFO"),
    ("error", "error-{time:YYYY-MM-DD}.log", "ERROR"),
)

# 幂等初始化标记与已挂的 sink（用可变 dict 避免 global 语句）
_state: dict[str, Any] = {"initialized": False, "sinks": []}


class _StreamToLogger:
    """把 print()/sys.stdout 的输出转发进 loguru，实现「print 保留 + 全部进日志文件」。

    - 非空输出按指定级别写入 loguru（控制台与文件都会出现）
    - 空白输出直接透传给原流（保持换行等行为）
    - 其余属性（buffer/isatty/fileno/encoding 等）通过 __getattr__ 透传原流，
      避免破坏依赖 sys.stdout 具体行为的第三方库
    """

    def __init__(self, original: TextIO, level: str) -> None:
        self._original = original
        self._level = level

    def write(self, message: str) -> None:
        if message and message.strip():
            getattr(logger, self._level)(message.rstrip())
        else:
            self._original.write(message)

    def flush(self) -> None:
        self._original.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_original"), name)


def _install_stdout_capture() -> None:
    """用 loguru 包裹 stdout/stderr，使所有 print 输出也能写入日志文件。"""
    sys.stdout = _StreamToLogger(sys.stdout, "info")  # type: ignore[assignment]
    sys.stderr = _StreamToLogger(sys.stderr, "warning")  # type: ignore[assignment]


def _log_root() -> Path:
    """日志根目录：``LOG_DIR`` 优先，默认项目根下的 ``logs/``。"""
    configured = os.getenv("LOG_DIR", "").strip()
    return Path(configured).expanduser() if configured else _PROJECT_ROOT / "logs"


def _retention_days() -> int:
    """保留天数：``LOG_RETENTION_DAYS`` 优先，非法值退回默认 30。"""
    raw = os.getenv("LOG_RETENTION_DAYS", "").strip()
    try:
        days = int(raw) if raw else _DEFAULT_RETENTION_DAYS
    except ValueError:
        return _DEFAULT_RETENTION_DAYS
    return days if days > 0 else _DEFAULT_RETENTION_DAYS


def purge_expired(
    directory: Path, *, days: int, now: float | None = None
) -> list[Path]:
    """删除目录下超过保留期的 ``*.log``；返回被删文件列表。"""
    if days <= 0 or not directory.is_dir():
        return []
    cutoff = (now if now is not None else time.time()) - days * 86400
    removed: list[Path] = []
    for path in directory.glob("*.log"):
        expired = False
        try:
            expired = path.is_file() and path.stat().st_mtime < cutoff
        except OSError:
            # 单个文件读不到（占用/权限）不应影响启动
            continue
        if not expired:
            continue
        try:
            path.unlink()
        except OSError:
            continue
        removed.append(path)
    return removed


def _clear_sinks() -> None:
    """移除本模块之前挂的 sink（测试里重复初始化时需要）。"""
    for sink_id in _state["sinks"]:
        with contextlib.suppress(ValueError):
            logger.remove(sink_id)
    _state["sinks"] = []


def init_logging() -> None:
    """初始化运行日志（幂等，重复调用安全）。"""
    if _state["initialized"]:
        return
    _state["initialized"] = True

    root = _log_root()
    days = _retention_days()
    try:
        root.mkdir(parents=True, exist_ok=True)

        # 标准 logging → loguru 桥接：项目里 logging.getLogger() 的日志统一进文件
        logging.basicConfig(level=logging.INFO)
        root_logger = logging.getLogger()
        if not any(isinstance(h, LoguruHandler) for h in root_logger.handlers):
            root_logger.addHandler(LoguruHandler())
        root_logger.setLevel(logging.INFO)

        # 这些 logger 已被挂上专属 LoguruHandler（uvicorn 系来自 nonebot 传入
        # uvicorn.run 的 LOGGING_CONFIG），但均未关闭传播，记录会继续上浮到 root
        # 被再次桥接 → 控制台/文件双打。关闭传播使每条记录只经一条链路进入 loguru。
        for name in ("uvicorn.error", "uvicorn.access"):
            logging.getLogger(name).propagate = False

        _clear_sinks()
        purged_total = 0
        for subdir, pattern, level in _CATEGORIES:
            category_dir = root / subdir
            category_dir.mkdir(parents=True, exist_ok=True)
            purged_total += len(purge_expired(category_dir, days=days))
            sink_id = logger.add(
                category_dir / pattern,
                level=level,
                rotation="00:00",
                retention=f"{days} days",
                encoding="utf-8",
                enqueue=True,
                diagnose=False,
                backtrace=False,
                format=_FILE_FORMAT,
            )
            _state["sinks"].append(sink_id)

        _install_stdout_capture()

        logger.info(
            "运行日志已初始化 -> {}（保留 {} 天，启动清理 {} 个过期文件）",
            root,
            days,
            purged_total,
        )
    except OSError as e:
        # 日志目录不可写时不能拖垮 bot，退化到仅控制台
        logger.warning("日志文件初始化失败，仅保留控制台输出: {}", e)

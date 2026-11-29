"""GameKee 的增量拉取：ETag 条件请求 → 解析 → 版本化产物。

GameKee 总表是单文件（87 个角色 / 189 个变体都在里面），所以没有「按页探测」
的必要：一次条件请求要么 304，要么就是整表更新，直接重建即可。
"""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gamekee.client import HTTP_NOT_MODIFIED, GamekeeError

if TYPE_CHECKING:
    from gamekee.adapter import GamekeeSpec
    from gamekee.client import GamekeeClient

logger = logging.getLogger(__name__)

KEEP_BUILDS = 4


@dataclass(frozen=True, slots=True)
class PullResult:
    """一次 pull 的结果。"""

    changed: bool
    version: str = ""
    records: int = 0
    skipped: bool = False

    def describe(self) -> str:
        if not self.changed:
            return "总表没有变化（304）"
        if self.skipped:
            return f"总表已变，但未写入版本（dry-run），解析出 {self.records} 条记录"
        return f"总表已更新：{self.records} 条记录，版本 {self.version}"


def _now() -> str:
    return datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")


def state_file(root: Path) -> Path:
    """增量状态文件路径。"""
    return root / "state.json"


def load_state(root: Path) -> dict[str, Any]:
    """读状态；损坏按空处理。"""
    path = state_file(root)
    if not path.is_file():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        logger.warning("状态文件损坏：%s", exc)
        return {}
    return doc if isinstance(doc, dict) else {}


def save_state(root: Path, state: dict[str, Any]) -> None:
    """原子写状态。"""
    path = state_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def current_link(root: Path) -> Path:
    """当前版本的软链接。"""
    return root / "current"


async def pull(
    client: GamekeeClient,
    spec: GamekeeSpec,
    root: Path,
    *,
    force: bool = False,
    dry_run: bool = False,
) -> PullResult:
    """条件请求总表；有变化就产出新版本。"""
    root.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 - 本地小目录
    state = load_state(root)
    etag = None if force else state.get("etag")
    etag_text = etag if isinstance(etag, str) else None
    fetched = await client.fetch_dataset(spec.dataset_url, etag=etag_text)
    if fetched.status == HTTP_NOT_MODIFIED:
        return PullResult(changed=False)
    if fetched.body is None:
        msg = f"总表返回空内容（HTTP {fetched.status}）"
        raise GamekeeError(msg)
    records = spec.parse_page(fetched.body)
    version = _now()
    if dry_run:
        return PullResult(
            changed=True, version=version, records=len(records), skipped=True
        )

    raw = root / "raw" / "dataset.json"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(fetched.body)

    build = root / "build" / version
    build.mkdir(parents=True, exist_ok=True)
    record_path = build / spec.record_file
    record_path.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    builds = list(state.get("builds") or [])
    builds.append(version)
    builds = builds[-KEEP_BUILDS:]
    state.update(
        {
            "etag": fetched.etag,
            "updated_at": version,
            "builds": builds,
            "records": len(records),
        }
    )
    save_state(root, state)
    _prune(root, builds)
    _promote(root, version)
    return PullResult(changed=True, version=version, records=len(records))


def _prune(root: Path, builds: list[str]) -> None:
    directory = root / "build"
    if not directory.is_dir():
        return
    keep = set(builds)
    for child in directory.iterdir():
        if child.is_dir() and child.name not in keep:
            shutil.rmtree(child, ignore_errors=True)


def _promote(root: Path, version: str) -> None:
    target = current_link(root)
    staging = root / f".current.{version}.tmp"
    if staging.is_symlink():
        staging.unlink()
    staging.symlink_to(Path("build") / version, target_is_directory=True)
    staging.replace(target)


def read_records(root: Path, spec: GamekeeSpec) -> list[dict[str, Any]]:
    """读当前版本的记录（没有版本时报错）。"""
    link = current_link(root)
    if not link.is_dir():
        msg = f"还没有构建版本：{root}"
        raise GamekeeError(msg)
    return json.loads((link / spec.record_file).read_text(encoding="utf-8"))

"""GBF 目录数据命令行：把构建产物灌进数据库，或做一次检索验证。

用法：
    python -m qq_bot.gbf load --data-dir data/gbf
    python -m qq_bot.gbf find 莉莉
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import asyncpg
import dotenv

from qq_bot.gbf.store import find_character, load_catalog, load_records
from qq_bot.memory.migrate import apply_migrations

if TYPE_CHECKING:
    from argparse import Namespace

ROOT = Path(__file__).resolve().parents[2]

logger = logging.getLogger("qq_bot.gbf")


def _dsn() -> str:
    from qq_bot.memory.dsn import database_url

    return database_url()


async def _open_pool() -> asyncpg.Pool:
    async def init(conn: asyncpg.Connection) -> None:
        await conn.set_type_codec(
            "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
        )

    return await asyncpg.create_pool(_dsn(), min_size=1, max_size=4, init=init)


def _resolve_records(data_dir: Path, version: str | None) -> tuple[Path, str]:
    if version:
        path = data_dir / "build" / version / "records.json"
        return path, version
    current = data_dir / "current"
    if current.exists():
        path = current.resolve() / "records.json"
        return path, path.parent.name
    builds = sorted((data_dir / "build").glob("*/records.json"))
    if not builds:
        msg = f"{data_dir} 下没有 records.json（先跑 huijiwiki pull）"
        raise SystemExit(msg)
    return builds[-1], builds[-1].parent.name


async def _run_load(args: Namespace) -> int:
    path, version = _resolve_records(Path(args.data_dir), args.version)
    records = load_records(path)
    built_at = None
    manifest = path.parent / "manifest.json"
    if manifest.is_file():
        try:
            built_at = json.loads(manifest.read_text(encoding="utf-8")).get("built_at")
        except (json.JSONDecodeError, OSError):
            built_at = None
    pool = await _open_pool()
    try:
        await apply_migrations(pool)
        stats = await load_catalog(
            pool, records, data_version=version, built_at=built_at
        )
    finally:
        await pool.close()
    print(stats.describe())  # noqa: T201 - CLI 输出
    return 0


async def _run_find(args: Namespace) -> int:
    pool = await _open_pool()
    try:
        rows = await find_character(pool, args.query, limit=args.limit)
    finally:
        await pool.close()
    if not rows:
        print("没有找到")  # noqa: T201 - CLI 输出
        return 0
    for row in rows:
        extra = f"（{row['name_jp']}）" if row.get("name_jp") else ""
        rarity = row["rarity"]
        line = f"{row['character_id']} {row['name']}{extra} {row['element']} {rarity}"
        print(line)  # noqa: T201 - CLI 输出
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qq_bot.gbf", description=__doc__)
    parser.add_argument("--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    load_parser = sub.add_parser("load", help="把产物灌进数据库")
    load_parser.add_argument("--data-dir", default="data/gbf", help="构建产物目录")
    load_parser.add_argument(
        "--version", default=None, help="指定版本目录（默认 current）"
    )
    load_parser.set_defaults(func=_run_load)
    find_parser = sub.add_parser("find", help="按名字/别名检索（冒烟用）")
    find_parser.add_argument("query")
    find_parser.add_argument("--limit", type=int, default=5)
    find_parser.set_defaults(func=_run_find)
    return parser


def main(argv: list[str] | None = None) -> int:
    # 从当前目录向上找 .env：worktree 里没有 .env，主仓库根目录才有
    dotenv.load_dotenv(dotenv.find_dotenv(usecwd=True))
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    return asyncio.run(args.func(args))


if __name__ == "__main__":
    sys.exit(main())

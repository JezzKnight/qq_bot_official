"""GBF 目录数据命令行：只做检索验证；入库请用 ``huijiwiki --game gbf load``。

用法：
    python -m qq_bot.gbf find 莉莉
    python -m qq_bot.gbf candidates --element 水 --roles 治疗
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import TYPE_CHECKING

import asyncpg
import dotenv

from qq_bot.gbf.query import find_candidates, find_character, find_item

if TYPE_CHECKING:
    from argparse import Namespace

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


async def _run_find(args: Namespace) -> int:
    pool = await _open_pool()
    try:
        if args.kind == "character":
            rows = await find_character(pool, args.query, limit=args.limit)
        else:
            rows = await find_item(pool, args.kind, args.query, limit=args.limit)
    finally:
        await pool.close()
    if not rows:
        print("没有找到")  # noqa: T201 - CLI 输出
        return 0
    for row in rows:
        extra = f"（{row['name_jp']}）" if row.get("name_jp") else ""
        item_id = row.get("character_id") or row.get("item_id")
        line = f"{item_id} {row['name']}{extra} {row['element']} {row['rarity']}"
        print(line)  # noqa: T201 - CLI 输出
    return 0


async def _run_candidates(args: Namespace) -> int:
    pool = await _open_pool()
    try:
        rows = await find_candidates(
            pool,
            element=args.element,
            roles=args.roles,
            tags=args.tags,
            limit=args.limit,
        )
    finally:
        await pool.close()
    if not rows:
        print("没有找到")  # noqa: T201 - CLI 输出
        return 0
    for row in rows:
        roles = "/".join(row.get("roles") or [])
        print(  # noqa: T201 - CLI 输出
            f"{row['character_id']} {row['name']} {row['element']} {roles}"
        )
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qq_bot.gbf", description=__doc__)
    parser.add_argument("--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    find_parser = sub.add_parser("find", help="按名字/别名检索")
    find_parser.add_argument("query")
    find_parser.add_argument(
        "--kind", choices=["character", "weapon", "summon"], default="character"
    )
    find_parser.add_argument("--limit", type=int, default=5)
    find_parser.set_defaults(func=_run_find)
    cand_parser = sub.add_parser("candidates", help="按属性/定位/标签筛 SSR 角色")
    cand_parser.add_argument("--element", choices=list("火水土风光暗"))
    cand_parser.add_argument(
        "--roles", nargs="*", choices=["治疗", "坦克", "输出", "辅助", "弱体"]
    )
    cand_parser.add_argument("--tags", nargs="*")
    cand_parser.add_argument("--limit", type=int, default=12)
    cand_parser.set_defaults(func=_run_candidates)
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

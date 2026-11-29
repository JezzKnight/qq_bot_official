"""命令行：按游戏探测、抓取、校验与切换版本。

用法::

    huijiwiki --game gbf check          # 一次请求问有没有变
    huijiwiki --game gbf pull           # 增量抓取并产出新版本
    huijiwiki --game gbf status         # 看本地游标与版本
    huijiwiki --game gbf verify         # 校验版本完整性与缩略图缺口
    huijiwiki --game gbf promote <版本>
    huijiwiki --game gbf load           # 把 current 产物灌进 PostgreSQL
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from huijiwiki.build import (
    PullOptions,
    check,
    latest_version,
    promote,
    pull,
    verify,
)
from huijiwiki.client import WikiClient
from huijiwiki.config import BuildLayout
from huijiwiki.games import GAMES, get_game
from huijiwiki.state import State

if TYPE_CHECKING:
    from collections.abc import Sequence

    from huijiwiki.adapter import GameSpec


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="huijiwiki",
        description="灰机 wiki 数据客户端：按游戏探测/抓取/校验数据表与缩略图。",
    )
    parser.add_argument(
        "--game",
        default="gbf",
        choices=sorted(GAMES),
        help="游戏适配器（默认 gbf）",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="产物根目录，默认 data/<game>",
    )
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="只探测有没有新改动（1 次请求）")

    pull_parser = sub.add_parser("pull", help="增量拉取数据表与缩略图")
    pull_parser.add_argument("--force", action="store_true", help="忽略缓存全量重抓")
    pull_parser.add_argument("--no-images", action="store_true", help="不下载缩略图")
    pull_parser.add_argument(
        "--image-limit",
        type=int,
        default=200,
        help="本次最多下载多少张缩略图（默认 200）",
    )
    pull_parser.add_argument(
        "--refresh-images", action="store_true", help="重新扫描全部缩略图"
    )
    pull_parser.add_argument(
        "--with-abilities",
        action="store_true",
        help="抓取角色页的奥义 / 技能 / 被动（每个角色 1 次请求）",
    )
    pull_parser.add_argument(
        "--ability-limit",
        type=int,
        default=0,
        help="本次最多抓多少个角色页（0 = 不限；建议先给小值试探）",
    )
    pull_parser.add_argument(
        "--refresh-abilities",
        action="store_true",
        help="无视缓存，重抓已抓过的角色页",
    )
    pull_parser.add_argument("--dry-run", action="store_true", help="只解析不落盘")

    sub.add_parser("status", help="查看本地游标、版本与缩略图数量")
    verify_parser = sub.add_parser("verify", help="校验版本完整性与缩略图缺口")
    verify_parser.add_argument("version", nargs="?", default=None)

    promote_parser = sub.add_parser("promote", help="把 current 切到指定版本")
    promote_parser.add_argument("version")

    load_parser = sub.add_parser("load", help="把产物灌进 PostgreSQL（需要 [db] 依赖）")
    load_parser.add_argument("version", nargs="?", default=None)
    load_parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL 连接串，默认读环境变量 DATABASE_URL",
    )
    load_parser.add_argument(
        "--ensure-schema",
        action="store_true",
        help="先幂等建表（表结构变更后首次使用需要）",
    )

    return parser


def _layout(args: argparse.Namespace, spec: GameSpec) -> BuildLayout:
    root = args.data_dir or Path("data") / spec.key
    return BuildLayout(root=root, spec=spec)


def _print_status(layout: BuildLayout, spec: GameSpec) -> None:
    state = State.load(layout.state_file)
    thumbs = (
        sum(1 for p in layout.thumbs_dir.iterdir() if p.is_file())
        if layout.thumbs_dir.is_dir()
        else 0
    )
    print(f"游戏：{spec.key}（{spec.host}）")
    print(f"最近检查：{state.checked_at or '从未'}")
    print(f"游标：{state.rc_cursor or '未设置'}")
    for key, page in sorted(state.pages.items()):
        last = page.last_modified or "-"
        print(f"  {key}: Last-Modified={last} sha1={page.sha1[:12]}")
    print(f"缩略图：{thumbs} 张，枚举完成={state.images_complete}")
    print(f"版本：{', '.join(state.builds) or '无'}（current={_current(layout)}）")


def _current(layout: BuildLayout) -> str:
    link = layout.current_link
    if link.is_symlink():
        return link.resolve().name
    return "未切换"


async def _run_load(args: argparse.Namespace, layout: BuildLayout) -> int:
    """把产物灌进 PostgreSQL；asyncpg 缺席时给出可操作的提示。"""
    import asyncpg

    from huijiwiki.db import ensure_schema, load_build

    dsn = args.database_url or os.environ.get("DATABASE_URL", "")
    if not dsn:
        print(
            "缺少数据库连接串：传 --database-url 或设置 DATABASE_URL",
            file=sys.stderr,
        )
        return 2

    async def init(conn: asyncpg.Connection) -> None:
        await conn.set_type_codec(
            "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
        )

    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=4, init=init)
    try:
        if args.ensure_schema:
            await ensure_schema(pool)
        stats = await load_build(pool, layout, args.version)
    finally:
        await pool.close()
    print(stats.describe())
    return 0


async def _run(args: argparse.Namespace, spec: GameSpec, layout: BuildLayout) -> int:
    if args.command == "load":
        return await _run_load(args, layout)
    client = WikiClient(spec)
    try:
        if args.command == "check":
            result = await check(client, layout, spec)
            print(result.describe())
        elif args.command == "pull":
            options = PullOptions(
                force=args.force,
                with_images=not args.no_images,
                image_limit=args.image_limit,
                refresh_images=args.refresh_images,
                with_abilities=args.with_abilities,
                ability_limit=args.ability_limit,
                refresh_abilities=args.refresh_abilities,
                dry_run=args.dry_run,
            )
            result = await pull(client, layout, spec, options)
            print(result.describe())
        elif args.command == "verify":
            report = verify(layout, args.version)
            print(json.dumps(report, ensure_ascii=False, indent=1))
        elif args.command == "promote":
            promote(layout, args.version)
            print(f"current -> {args.version}")
        elif args.command == "status":
            _print_status(layout, spec)
            if latest_version(layout) is None:
                print("提示：还没有构建版本，先跑 pull")
        else:  # pragma: no cover - argparse 已保证
            print(f"未知命令：{args.command}", file=sys.stderr)
            return 2
    finally:
        await client.aclose()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口。"""
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    spec = get_game(args.game)
    layout = _layout(args, spec)
    try:
        return asyncio.run(_run(args, spec, layout))
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

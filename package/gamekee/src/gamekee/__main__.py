"""命令行：拉取/查看 GameKee 的总表数据。

用法::

    gamekee --game bd2 --data-dir data/bd2 pull     # 条件请求总表，有变则产出新版本
    gamekee --game bd2 --data-dir data/bd2 check    # 只看总表有没有变
    gamekee --game bd2 --data-dir data/bd2 status   # 看本地版本与记录数
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from gamekee.build import load_state, pull
from gamekee.client import HTTP_NOT_MODIFIED, GamekeeClient
from gamekee.games import GAMES, get_game

if TYPE_CHECKING:
    from collections.abc import Sequence

    from gamekee.adapter import GamekeeSpec


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gamekee",
        description="GameKee 数据客户端：多游戏的总表拉取与本地版本。",
    )
    parser.add_argument(
        "--game", default="bd2", choices=sorted(GAMES), help="游戏适配器（默认 bd2）"
    )
    parser.add_argument(
        "--data-dir", type=Path, default=None, help="产物根目录，默认 data/<game>"
    )
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")

    sub = parser.add_subparsers(dest="command", required=True)
    check_parser = sub.add_parser("check", help="条件请求总表，报告是否变化")
    check_parser.add_argument("--force", action="store_true", help="忽略 ETag 强制重抓")
    pull_parser = sub.add_parser("pull", help="拉取总表并产出新版本")
    pull_parser.add_argument("--force", action="store_true", help="忽略 ETag 强制重抓")
    pull_parser.add_argument("--dry-run", action="store_true", help="只解析不落盘")
    sub.add_parser("status", help="查看本地版本与记录数")
    return parser


def _root(args: argparse.Namespace, spec: GamekeeSpec) -> Path:
    return args.data_dir or Path("data") / spec.key


async def _run(args: argparse.Namespace, spec: GamekeeSpec, root: Path) -> int:
    client = GamekeeClient(spec.alias)
    try:
        if args.command == "pull":
            result = await pull(
                client, spec, root, force=args.force, dry_run=args.dry_run
            )
            print(result.describe())
        elif args.command == "check":
            etag = None if args.force else load_state(root).get("etag")
            fetched = await client.fetch_dataset(
                spec.dataset_url, etag=etag if isinstance(etag, str) else None
            )
            if fetched.status == HTTP_NOT_MODIFIED:
                print("总表没有变化（304）")
            else:
                records = spec.parse_page(fetched.body or b"{}")
                print(f"总表已变化：解析出 {len(records)} 条记录（未写入）")
        else:
            state = load_state(root)
            print(f"游戏：{spec.key}（{spec.title}）alias={spec.alias}")
            print(f"ETag：{state.get('etag') or '-'}")
            print(f"最近更新：{state.get('updated_at') or '-'}")
            print(f"记录数：{state.get('records') or 0}")
            print(f"版本：{', '.join(state.get('builds') or []) or '无'}")
            link = root / "current"
            if link.is_symlink():
                records_file = link.resolve() / spec.record_file
                if records_file.is_file():
                    current = json.loads(records_file.read_text(encoding="utf-8"))
                    print(f"current：{len(current)} 条")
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
    root = _root(args, spec)
    try:
        return asyncio.run(_run(args, spec, root))
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())

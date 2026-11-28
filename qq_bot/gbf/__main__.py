# ruff: noqa: T201  # 命令行入口用 print 输出
"""命令行入口：``python -m qq_bot.gbf check|pull|verify|promote|status``。"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path

from qq_bot.gbf.build import BuildError, check, latest_version, promote, pull, verify
from qq_bot.gbf.client import GbfClient, GbfError
from qq_bot.gbf.config import BuildLayout
from qq_bot.gbf.state import State

logger = logging.getLogger("qq_bot.gbf")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m qq_bot.gbf", description="GBF 角色数据流水线"
    )
    parser.add_argument(
        "--data-dir", type=Path, default=None, help="产物目录（默认 data/gbf）"
    )
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check", help="只探测 Data 页有没有改动（1 个请求）")

    pull_parser = sub.add_parser("pull", help="抓取数据表与缩略图，产出新版本")
    pull_parser.add_argument("--force", action="store_true", help="无视游标，强制重抓")
    pull_parser.add_argument("--no-images", action="store_true", help="不处理缩略图")
    pull_parser.add_argument(
        "--image-limit", type=int, default=200, help="本次最多下载多少张缩略图"
    )
    pull_parser.add_argument(
        "--refresh-images", action="store_true", help="图片已扫完也重新枚举"
    )
    pull_parser.add_argument("--dry-run", action="store_true", help="只抓表不落盘")

    verify_parser = sub.add_parser("verify", help="校验版本产物")
    verify_parser.add_argument("version", nargs="?", default=None)

    promote_parser = sub.add_parser("promote", help="切换 current 到指定版本")
    promote_parser.add_argument("version")

    sub.add_parser("status", help="查看游标与最新版本")
    return parser


def _print_status(layout: BuildLayout) -> None:
    state = State.load(layout.state_file)
    print(
        json.dumps(
            {
                "rc_cursor": state.rc_cursor,
                "checked_at": state.checked_at,
                "images_last": state.images_last,
                "images_complete": state.images_complete,
                "builds": state.builds,
                "latest": latest_version(layout),
            },
            ensure_ascii=False,
            indent=1,
        )
    )


async def _check(layout: BuildLayout) -> int:
    client = GbfClient()
    try:
        result = await check(client, layout)
    except GbfError as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    finally:
        await client.aclose()
    print(result.describe())
    return 0


async def _pull(args: argparse.Namespace, layout: BuildLayout) -> int:
    client = GbfClient()
    try:
        result = await pull(
            client,
            layout,
            force=args.force,
            with_images=not args.no_images,
            image_limit=args.image_limit,
            refresh_images=args.refresh_images,
            dry_run=args.dry_run,
        )
    except (GbfError, BuildError) as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    finally:
        await client.aclose()
    print(result.describe())
    return 0


def _verify(args: argparse.Namespace, layout: BuildLayout) -> int:
    try:
        report = verify(layout, args.version)
    except BuildError as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0


def _promote(args: argparse.Namespace, layout: BuildLayout) -> int:
    try:
        promote(layout, args.version)
    except BuildError as exc:
        print(f"失败：{exc}", file=sys.stderr)
        return 1
    print(f"current → {args.version}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    layout = BuildLayout(root=args.data_dir) if args.data_dir else BuildLayout()
    if args.command == "status":
        _print_status(layout)
        return 0
    if args.command == "check":
        return asyncio.run(_check(layout))
    if args.command == "pull":
        return asyncio.run(_pull(args, layout))
    if args.command == "verify":
        return _verify(args, layout)
    return _promote(args, layout)


if __name__ == "__main__":
    raise SystemExit(main())

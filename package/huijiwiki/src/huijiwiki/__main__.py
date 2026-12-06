"""命令行：按游戏探测、抓取、校验、上传与切换版本。

用法::

    huijiwiki --game gbf check          # 一次请求问有没有变
    huijiwiki --game gbf pull           # 增量抓取并产出新版本
    huijiwiki --game gbf sync           # 把本地缩略图补齐到对象存储
    huijiwiki --game gbf status         # 看本地游标与版本
    huijiwiki --game gbf verify         # 校验版本完整性与缩略图缺口
    huijiwiki --game gbf promote <版本>
    huijiwiki --game gbf load           # 把 current 产物灌进 PostgreSQL

对象存储走环境变量：``S3_ENDPOINT``/``S3_BUCKET``/``S3_REGION``/``S3_PREFIX``
（凭据 ``S3_ACCESS_KEY``/``S3_SECRET_KEY``），也可用同名参数覆盖。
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
    sync_images,
    verify,
)
from huijiwiki.client import WikiClient
from huijiwiki.config import BuildLayout
from huijiwiki.env import load_env_file
from huijiwiki.games import GAMES, get_game
from huijiwiki.state import State
from huijiwiki.storage import StorageSettings, open_store

if TYPE_CHECKING:
    from collections.abc import Sequence

    from huijiwiki.adapter import GameSpec
    from huijiwiki.storage import ObjectStore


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
    _add_pull_flags(pull_parser)
    _add_storage_flags(pull_parser)

    sync_parser = sub.add_parser("sync", help="把本地缩略图补齐到对象存储")
    sync_parser.add_argument(
        "--catalog", default=None, help="只同步某个目录（characters/weapons/summons）"
    )
    sync_parser.add_argument("--dry-run", action="store_true", help="只统计不真正上传")
    _add_storage_flags(sync_parser)

    news_parser = sub.add_parser("news", help="抓取更新记录（最近几天或指定日期）")
    news_parser.add_argument("--date", default=None, help="只抓某一天，格式 YYYY-MM-DD")
    news_parser.add_argument("--days", type=int, default=3, help="抓最近几天（默认 3）")
    news_parser.add_argument("--force", action="store_true", help="已入库的日期也重抓")
    news_parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL 连接串，默认读环境变量 DATABASE_URL",
    )

    boss_parser = sub.add_parser("boss", help="抓取 Boss 机制页并入库")
    boss_parser.add_argument(
        "--name", action="append", default=None, help="Boss 名，可重复"
    )
    boss_parser.add_argument("--all", action="store_true", help="枚举 Boss/ 全部页面")
    boss_parser.add_argument("--limit", type=int, default=20, help="--all 时最多抓几个")
    boss_parser.add_argument("--refresh", action="store_true", help="已入库的也重抓")
    _add_db_flags(boss_parser)

    jobs_parser = sub.add_parser("jobs", help="抓取主角职业页并入库")
    jobs_parser.add_argument("--limit", type=int, default=60, help="最多抓几个职业")
    jobs_parser.add_argument("--refresh", action="store_true", help="已入库的也重抓")
    _add_db_flags(jobs_parser)

    reprofile_parser = sub.add_parser(
        "reprofile", help="按最新画像规则重算角色 roles/tags（不访问 wiki）"
    )
    _add_db_flags(reprofile_parser)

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


def _add_pull_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--force", action="store_true", help="忽略缓存全量重抓")
    parser.add_argument("--no-images", action="store_true", help="不下载缩略图")
    parser.add_argument(
        "--image-limit",
        type=int,
        default=200,
        help="本次最多下载多少张缩略图（默认 200，0 = 不限）",
    )
    parser.add_argument(
        "--refresh-images", action="store_true", help="重新扫描全部缩略图"
    )
    parser.add_argument(
        "--with-abilities",
        action="store_true",
        help="抓取角色页的奥义 / 技能 / 被动（每个角色 1 次请求）",
    )
    parser.add_argument(
        "--ability-limit",
        type=int,
        default=0,
        help="本次最多抓多少个角色页（0 = 不限；建议先给小值试探）",
    )
    parser.add_argument(
        "--refresh-abilities",
        action="store_true",
        help="无视缓存，重抓已抓过的角色页",
    )
    parser.add_argument("--dry-run", action="store_true", help="只解析不落盘")


def _add_storage_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--storage",
        choices=("local", "s3"),
        default=os.getenv("STORAGE_BACKEND", "local"),
        help="对象存储后端（默认 local：只落本地 thumbs/）",
    )
    parser.add_argument("--s3-endpoint", default=os.getenv("S3_ENDPOINT", ""))
    parser.add_argument("--s3-bucket", default=os.getenv("S3_BUCKET", ""))
    parser.add_argument("--s3-region", default=os.getenv("S3_REGION", ""))
    parser.add_argument("--s3-prefix", default=os.getenv("S3_PREFIX", ""))


def _layout(args: argparse.Namespace, spec: GameSpec) -> BuildLayout:
    root = args.data_dir or Path("data") / spec.key
    return BuildLayout(root=root, spec=spec)


def _storage(args: argparse.Namespace, layout: BuildLayout) -> ObjectStore | None:
    """按参数/环境变量打开对象存储；local 或配置不全时返回 None。"""
    settings = StorageSettings(
        backend=args.storage,
        endpoint=args.s3_endpoint,
        bucket=args.s3_bucket,
        region=args.s3_region,
        prefix=args.s3_prefix,
    )
    if settings.backend == "local":
        return None
    if not settings.endpoint or not settings.bucket:
        print(
            "s3 后端需要 --s3-endpoint 与 --s3-bucket（或环境变量）",
            file=sys.stderr,
        )
        return None
    return open_store(settings, local_root=layout.thumbs_dir)


def _print_status(layout: BuildLayout, spec: GameSpec) -> None:
    state = State.load(layout.state_file)
    print(f"游戏：{spec.key}（{spec.host}）")
    print(f"最近检查：{state.checked_at or '从未'}")
    print(f"游标：{state.rc_cursor or '未设置'}")
    for key, page in sorted(state.pages.items()):
        last = page.last_modified or "-"
        print(f"  {key}: Last-Modified={last} sha1={page.sha1[:12]}")
    for key in spec.catalogs:
        directory = layout.thumbs_dir_for(key)
        count = (
            sum(1 for p in directory.iterdir() if p.is_file())
            if directory.is_dir()
            else 0
        )
        progress = state.images.get(key)
        done = bool(progress and progress.complete)
        print(f"缩略图 {key}：{count} 张，枚举完成={done}")
    print(f"版本：{', '.join(state.builds) or '无'}（current={_current(layout)}）")


def _current(layout: BuildLayout) -> str:
    link = layout.current_link
    if link.is_symlink():
        return link.resolve().name
    return "未切换"


def _add_db_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL 连接串，默认读环境变量 DATABASE_URL",
    )
    parser.add_argument("--ensure-schema", action="store_true", help="先幂等建表")


async def _open_pool(args: argparse.Namespace):
    import asyncpg

    dsn = args.database_url or os.environ.get("DATABASE_URL", "")
    if not dsn:
        print(
            "缺少数据库连接串：传 --database-url 或设置 DATABASE_URL",
            file=sys.stderr,
        )
        return None

    async def init(conn: asyncpg.Connection) -> None:
        await conn.set_type_codec(
            "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
        )

    return await asyncpg.create_pool(dsn, min_size=1, max_size=3, init=init)


def _boss_title(page_title: str) -> str:
    """Boss 页面标题去掉命名空间前缀，展示用。"""
    return page_title.removeprefix("Boss/")


async def _run_boss(args: argparse.Namespace, client: WikiClient) -> int:
    """抓 Boss 机制页：BOSS信息 + 特动表。"""
    from huijiwiki.db import ensure_schema, save_boss
    from huijiwiki.feeds.boss import parse_boss_page

    pool = await _open_pool(args)
    if pool is None:
        return 2
    saved = total = 0
    try:
        if args.ensure_schema:
            await ensure_schema(pool)
        titles = [f"Boss/{name}" for name in (args.name or [])]
        if args.all:
            page = await client.get_json(
                {
                    "action": "query",
                    "format": "json",
                    "formatversion": "2",
                    "list": "allpages",
                    "apprefix": "Boss/",
                    "apnamespace": "0",
                    "aplimit": str(min(args.limit, 500)),
                }
            )
            titles = [item["title"] for item in page["query"]["allpages"]]
        if not args.refresh and titles:
            async with pool.acquire() as conn:
                existing = {
                    row["boss_key"]
                    for row in await conn.fetch(
                        "SELECT boss_key FROM gbf_boss WHERE boss_key = ANY($1)",
                        titles,
                    )
                }
            titles = [title for title in titles if title not in existing]
        for title in titles:
            page = await client.get_json(
                {
                    "action": "query",
                    "format": "json",
                    "formatversion": "2",
                    "prop": "revisions",
                    "rvslots": "main",
                    "rvprop": "content",
                    "redirects": "1",
                    "titles": title,
                }
            )
            pages = page["query"]["pages"]
            if not pages or "revisions" not in pages[0]:
                print(f"{title}：页面不存在")
                continue
            text = pages[0]["revisions"][0]["slots"]["main"]["content"]
            record = parse_boss_page(text)
            count = await save_boss(pool, title, _boss_title(title), record)
            saved += 1
            total += count
            hp = record["hp"] or "-"
            print(f"{title}：特动 {count} 条（{record['element']} / HP {hp}）")
    finally:
        await pool.close()
    print(f"入库 {saved} 个 Boss、{total} 条特动")
    return 0


async def _run_jobs(args: argparse.Namespace, client: WikiClient) -> int:
    """抓主角职业页：职业信息 + 主角技能。"""
    from huijiwiki.db import ensure_schema, save_job
    from huijiwiki.feeds.job import parse_job_page
    from huijiwiki.tabx import parse_tabx

    pool = await _open_pool(args)
    if pool is None:
        return 2
    saved = total = 0
    try:
        if args.ensure_schema:
            await ensure_schema(pool)
        table = await client.get_json(
            {
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "prop": "revisions",
                "rvslots": "main",
                "rvprop": "content",
                "titles": "Data:职业列表.tabx",
            }
        )
        body = table["query"]["pages"][0]["revisions"][0]["slots"]["main"]["content"]
        names = [
            str(row.get("job_name") or "").strip()
            for row in parse_tabx(body.encode(), numeric_id=False)
            if row.get("job_name")
        ]
        titles = names[: args.limit]
        if not args.refresh and titles:
            async with pool.acquire() as conn:
                existing = {
                    row["job_key"]
                    for row in await conn.fetch(
                        "SELECT job_key FROM gbf_job WHERE job_key = ANY($1)", titles
                    )
                }
            titles = [title for title in titles if title not in existing]
        for title in titles:
            page = await client.get_json(
                {
                    "action": "query",
                    "format": "json",
                    "formatversion": "2",
                    "prop": "revisions",
                    "rvslots": "main",
                    "rvprop": "content",
                    "titles": title,
                }
            )
            pages = page["query"]["pages"]
            if not pages or "revisions" not in pages[0]:
                print(f"{title}：页面不存在")
                continue
            text = pages[0]["revisions"][0]["slots"]["main"]["content"]
            record = parse_job_page(text)
            count = await save_job(pool, title, record)
            saved += 1
            total += count
            print(f"{title}：技能 {count} 条")
    finally:
        await pool.close()
    print(f"入库 {saved} 个职业、{total} 条技能")
    return 0


async def _run_reprofile(args: argparse.Namespace) -> int:
    """按最新规则重算画像；只读 gbf_ability，不访问 wiki。"""
    import asyncpg

    from huijiwiki.db import ensure_schema, reprofile_characters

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
        await ensure_schema(pool)
        count = await reprofile_characters(pool)
    finally:
        await pool.close()
    print(f"已重算 {count} 个角色的画像")
    return 0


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
            applied = await ensure_schema(pool)
            if applied:
                print(f"已应用迁移：{', '.join(applied)}")
        stats = await load_build(pool, layout, args.version)
    finally:
        await pool.close()
    print(stats.describe())
    return 0


async def _run_news(args: argparse.Namespace, spec: GameSpec) -> int:
    """抓更新记录并入库。"""
    import asyncpg

    from huijiwiki.db import ensure_schema, has_news_day, save_news_day
    from huijiwiki.feeds.news import fetch_news_day, latest_news_dates

    dsn = args.database_url or os.environ.get("DATABASE_URL", "")
    if not dsn:
        print(
            "缺少数据库连接串：传 --database-url 或设置 DATABASE_URL",
            file=sys.stderr,
        )
        return 2
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=4)
    client = WikiClient(spec)
    try:
        await ensure_schema(pool)
        dates = (
            [args.date]
            if args.date
            else await latest_news_dates(client, limit=args.days)
        )
        for date in dates:
            if not args.force and await has_news_day(pool, date):
                print(f"{date} 已入库，跳过")
                continue
            day, page = await fetch_news_day(client, date)
            count = await save_news_day(pool, day)
            summary = "、".join(f"{s.title} {len(s.items)}" for s in day.sections)
            print(f"{date}（{page}）：{count} 条 — {summary}")
    finally:
        await client.aclose()
        await pool.close()
    return 0


async def _dispatch_offline(
    args: argparse.Namespace, spec: GameSpec, layout: BuildLayout
) -> int | None:
    """不需要访问 wiki 的命令（load/sync/news/reprofile）先在这里处理。"""
    if args.command == "load":
        return await _run_load(args, layout)
    if args.command == "reprofile":
        return await _run_reprofile(args)
    if args.command == "news":
        return await _run_news(args, spec)
    if args.command != "sync":
        return None
    store = _storage(args, layout)
    if store is None:
        print("sync 需要 s3 后端配置", file=sys.stderr)
        return 2
    result = await sync_images(
        store, layout, spec, catalog=args.catalog, dry_run=args.dry_run
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


async def _run(args: argparse.Namespace, spec: GameSpec, layout: BuildLayout) -> int:
    early = await _dispatch_offline(args, spec, layout)
    if early is not None:
        return early
    client = WikiClient(spec)
    try:
        if args.command == "check":
            print((await check(client, layout, spec)).describe())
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
                upload=_storage(args, layout),
            )
            print((await pull(client, layout, spec, options)).describe())
        elif args.command == "verify":
            report = verify(layout, spec, args.version)
            print(json.dumps(report, ensure_ascii=False, indent=1))
        elif args.command == "promote":
            promote(layout, args.version)
            print(f"current -> {args.version}")
        elif args.command == "boss":
            return await _run_boss(args, client)
        elif args.command == "jobs":
            return await _run_jobs(args, client)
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
    # bot.py 之外没有 dotenv 加载，这里补一次，让 .env 里的 DATABASE_URL / S3_* 生效
    load_env_file()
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

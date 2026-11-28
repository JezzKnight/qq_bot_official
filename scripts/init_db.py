"""一次性初始化 PostgreSQL：建库；建表由 bot 启动时的迁移自动完成。

用法：
    uv run python scripts/init_db.py                    # 按 .env 的 DATABASE_URL 建库
    uv run python scripts/init_db.py --create-user      # 角色不存在时一并创建
    uv run python scripts/init_db.py --database qq_bot  # 覆盖库名

连接参数全部来自 ``DATABASE_URL`` 一行连接串（见 ``qq_bot/memory/dsn.py``）：
脚本从中解析出用户、密码、主机、端口与库名，再换到维护库 ``postgres`` 执行 DDL。

只做两件事：
1. 连到维护库 ``postgres``，检查目标库是否存在，不存在就 ``CREATE DATABASE``；
2. 打印下一步。表结构不在这里建——``apply_migrations()`` 会在 bot 第一次连库时
   按 ``qq_bot/memory/schema/v*.sql`` 增量建表，重复启动是幂等的。

脚本可重复执行：库已存在时只打印状态，不做任何修改。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

import asyncpg
from dotenv import load_dotenv

# 允许直接 `python scripts/init_db.py` 运行
_REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO_ROOT))

load_dotenv(_REPO_ROOT / ".env")

from qq_bot.memory.dsn import (
    DatabaseUrl,
    DatabaseUrlError,
    database_url,
    parse_database_url,
)

_MAINTENANCE_DB = "postgres"


def _parse_target() -> DatabaseUrl:
    """从 .env 的 DATABASE_URL 解析连接参数。"""
    return parse_database_url(database_url())


def _ident(name: str) -> str:
    """只允许普通标识符，避免把用户输入拼进 DDL 时被注入。"""
    if not name or not all(ch.isalnum() or ch == "_" for ch in name):
        msg = f"非法标识符: {name!r}"
        raise ValueError(msg)
    if name[0].isdigit():
        msg = f"标识符不能以数字开头: {name!r}"
        raise ValueError(msg)
    return f'"{name}"'


async def init(database: str | None, *, create_user: bool) -> int:
    try:
        base = _parse_target()
    except DatabaseUrlError as exc:
        print(f"{exc}；检查 .env 的 DATABASE_URL", file=sys.stderr)
        return 1
    if not base.user:
        print(
            "DATABASE_URL 缺少用户名（形如 postgresql://user:pass@host:5432/db）",
            file=sys.stderr,
        )
        return 1
    user = base.user
    target = database or base.database
    try:
        conn = await asyncpg.connect(base.render(database=_MAINTENANCE_DB))
    except Exception as exc:
        print(f"连不上 PostgreSQL（{_MAINTENANCE_DB} 库）: {exc}", file=sys.stderr)
        print(
            "检查 .env 的 DATABASE_URL，"
            "以及 docker 容器是否把端口发布到 127.0.0.1:5432。",
            file=sys.stderr,
        )
        return 1

    try:
        role_exists = await conn.fetchval(
            "SELECT 1 FROM pg_roles WHERE rolname = $1", user
        )
        if not role_exists:
            if not create_user:
                print(
                    f"角色 {user!r} 不存在。用 superuser 建角色，"
                    "或加 --create-user 让脚本建（需要 CREATEROLE 权限）。",
                    file=sys.stderr,
                )
                return 1
            literal = await conn.fetchval("SELECT quote_literal($1)", base.password)
            await conn.execute(f"CREATE ROLE {_ident(user)} LOGIN PASSWORD {literal}")
            print(f"已创建角色 {user}")

        db_exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", target
        )
        if db_exists:
            print(f"数据库 {target} 已存在，跳过创建")
        else:
            await conn.execute(f"CREATE DATABASE {_ident(target)} OWNER {_ident(user)}")
            print(f"已创建数据库 {target}（owner={user}）")
    finally:
        await conn.close()

    print("下一步：./run_bot.sh 启动 bot，启动时会自动建表（schema v11）。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="初始化 PostgreSQL：按 DATABASE_URL 建库（表由 bot 启动时迁移）"
    )
    parser.add_argument(
        "--database",
        default=None,
        help="目标库名，默认取 DATABASE_URL 里的库名",
    )
    parser.add_argument(
        "--create-user",
        action="store_true",
        help="角色不存在时用 DATABASE_URL 里的密码创建（需要 CREATEROLE 权限）",
    )
    args = parser.parse_args()
    try:
        return asyncio.run(init(args.database, create_user=args.create_user))
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

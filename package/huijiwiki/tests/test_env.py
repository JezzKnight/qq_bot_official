"""``.env`` 轻量加载（不依赖 python-dotenv）。"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from huijiwiki.env import load_env_file, parse_env

if TYPE_CHECKING:
    from pathlib import Path


def test_parse_env_handles_quotes_comments_and_export() -> None:
    text = """
    # 注释
    DATABASE_URL=postgresql://u:p@127.0.0.1:5432/db
    export S3_BUCKET="game"
    S3_ACCESS_KEY='AK'
    EMPTY=
    """
    values = parse_env(text)
    assert values["DATABASE_URL"] == "postgresql://u:p@127.0.0.1:5432/db"
    assert values["S3_BUCKET"] == "game"
    assert values["S3_ACCESS_KEY"] == "AK"
    assert values["EMPTY"] == ""
    assert "注释" not in values


def test_load_env_file_does_not_override_by_default(
    tmp_path: Path, monkeypatch
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("HUJIIWIKI_TEST_KEY=from_file\n", encoding="utf-8")
    monkeypatch.delenv("HUJIIWIKI_TEST_KEY", raising=False)

    assert load_env_file(env_file) == env_file
    assert os.environ["HUJIIWIKI_TEST_KEY"] == "from_file"

    env_file.write_text("HUJIIWIKI_TEST_KEY=changed\n", encoding="utf-8")
    load_env_file(env_file)
    assert os.environ["HUJIIWIKI_TEST_KEY"] == "from_file"  # 默认不覆盖

    load_env_file(env_file, override=True)
    assert os.environ["HUJIIWIKI_TEST_KEY"] == "changed"


def test_load_env_file_missing(tmp_path: Path) -> None:
    assert load_env_file(tmp_path / "nope.env") is None

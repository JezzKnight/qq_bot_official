"""CLI 辅助：Boss 展示标题去掉命名空间前缀。"""

from __future__ import annotations

from huijiwiki.__main__ import _boss_title


def test_boss_title_strips_namespace() -> None:
    assert _boss_title("Boss/光龙HL") == "光龙HL"
    assert _boss_title("光龙HL") == "光龙HL"

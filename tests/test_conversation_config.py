"""conversation.yaml 的解析与 AUTO_CONVERSATION_ENABLED 开关。"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

from qq_bot.chat.conversation_config import (
    ConversationConfigError,
    load_conversation_config,
)

SAMPLE = """\
presence:
  rate: 0.42
  window_sec: 120
  mute_words: [闭嘴, 安静]
  ignore_openids: [U1]
repeat:
  enabled: false
  min_users: 5
keyword:
  words: 大肥鱼,肥鱼
  cooldown_sec: 1
policy:
  force_score: 0.8
judge:
  enabled: false
graph:
  enabled: false
"""


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "conversation.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_loads_yaml_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUTO_CONVERSATION_ENABLED", raising=False)
    cfg = load_conversation_config(_write(tmp_path, SAMPLE))
    assert cfg.enabled is True
    assert cfg.graph_enabled is False
    assert cfg.presence.rate == pytest.approx(0.42)
    assert cfg.presence.window_sec == pytest.approx(120)
    assert cfg.presence.mute_words == ("闭嘴", "安静")
    assert cfg.presence.ignore_openids == frozenset({"U1"})
    assert cfg.presence.repeat_enabled is False
    assert cfg.presence.repeat_min_users == 5
    assert cfg.presence.keywords == ("大肥鱼", "肥鱼")
    assert cfg.presence.keyword_cooldown_sec == pytest.approx(1)
    assert cfg.presence.policy_force_score == pytest.approx(0.8)
    assert cfg.presence.judge_enabled is False


def test_switch_off_only_leaves_mention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AUTO_CONVERSATION_ENABLED", "false")
    cfg = load_conversation_config(_write(tmp_path, "presence:\n  rate: 0.6\n"))
    assert cfg.enabled is False
    assert cfg.presence.enabled is False


@pytest.mark.parametrize("value", ["true", "1", "yes", "on", "TRUE"])
def test_switch_on_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("AUTO_CONVERSATION_ENABLED", value)
    cfg = load_conversation_config(_write(tmp_path, ""))
    assert cfg.enabled is True


def test_missing_file_returns_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AUTO_CONVERSATION_ENABLED", raising=False)
    cfg = load_conversation_config(tmp_path / "nope.yaml")
    assert cfg.enabled is True
    assert cfg.presence.rate == pytest.approx(0.2)
    assert cfg.graph_enabled is True


def test_invalid_switch_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUTO_CONVERSATION_ENABLED", "maybe")
    with pytest.raises(ConversationConfigError):
        load_conversation_config(_write(tmp_path, ""))


def test_section_must_be_mapping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AUTO_CONVERSATION_ENABLED", raising=False)
    with pytest.raises(ConversationConfigError):
        load_conversation_config(_write(tmp_path, "presence: [1, 2]\n"))


def test_bad_type_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AUTO_CONVERSATION_ENABLED", raising=False)
    with pytest.raises(ConversationConfigError):
        load_conversation_config(_write(tmp_path, "presence:\n  rate: 快\n"))

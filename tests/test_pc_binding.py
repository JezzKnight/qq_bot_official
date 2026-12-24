"""绑定码与绑定串。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from qq_bot.pc.binding import BindingCodes, Owner, encode_bind_string
from qq_bot.pc.protocol import decode_bind_string

OWNER = Owner("bot", "user")


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 24, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


def test_code_can_be_used_once() -> None:
    codes = BindingCodes()
    code = codes.issue(OWNER, "m1")

    ticket = codes.consume(code)

    assert ticket is not None
    assert (ticket.owner, ticket.origin_msg_id) == (OWNER, "m1")
    assert codes.consume(code) is None


def test_code_expires_after_ten_minutes() -> None:
    clock = Clock()
    codes = BindingCodes(clock)
    code = codes.issue(OWNER, "m1")
    clock.now += timedelta(minutes=10)
    assert codes.consume(code) is None


def test_reissue_invalidates_only_the_same_owners_code() -> None:
    codes = BindingCodes()
    other = Owner("bot2", "user")
    old = codes.issue(OWNER, "m1")
    others = codes.issue(other, "m2")
    new = codes.issue(OWNER, "m3")

    assert codes.consume(old) is None
    assert codes.consume(new) is not None
    assert codes.consume(others) is not None


def test_bind_string_roundtrip() -> None:
    text = encode_bind_string("203.0.113.5:8765", "ab" * 32, "code-_1")

    assert text.startswith("QQPC1-")
    assert "203.0.113.5" not in text
    payload = decode_bind_string(f"  {text}\n")
    assert (payload.a, payload.f, payload.c) == (
        "203.0.113.5:8765",
        "ab" * 32,
        "code-_1",
    )

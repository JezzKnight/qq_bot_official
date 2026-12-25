"""身份、配对码与猜码限制。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from qq_bot.pc.binding import (
    GuessLimiter,
    Identity,
    hash_secret,
    new_pair_code,
    normalize_pair_code,
)
from qq_bot.pc.protocol import PAIR_CODE_ALPHABET, BindingKind

ALICE = Identity("bot", "", "alice")


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 26, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


def test_identity_is_equal_only_when_all_three_match() -> None:
    others = [
        Identity("bot2", "", "alice"),
        Identity("bot", "g1", "alice"),
        Identity("bot", "", "bob"),
    ]
    assert ALICE == Identity("bot", "", "alice")
    assert all(other != ALICE for other in others)


def test_identity_kind_tails_and_completeness() -> None:
    group = Identity("bot", "GROUP-d4e5f6", "OPENID-a1b2c3")
    assert (group.kind, group.tail, group.group_tail) == (
        BindingKind.GROUP,
        "a1b2c3",
        "d4e5f6",
    )
    assert (ALICE.kind, ALICE.group_tail) == (BindingKind.PRIVATE, None)
    assert ALICE.is_complete
    assert not Identity("", "", "alice").is_complete
    assert not Identity("bot", "g1", "").is_complete


def test_pair_code_uses_unambiguous_alphabet() -> None:
    codes = {new_pair_code() for _ in range(200)}
    assert len(codes) == 200
    assert all(
        len(code) == 8 and set(code) <= set(PAIR_CODE_ALPHABET) for code in codes
    )
    assert not set("0O1IL") & set(PAIR_CODE_ALPHABET)
    assert len(PAIR_CODE_ALPHABET) == 31


def test_pair_code_spellings_normalize_to_the_same_hash() -> None:
    spellings = ["K7M4QX2P", "k7m4-qx2p", " K7M4 - QX2P ", "k7m4\u3000qx2p"]
    assert {hash_secret(normalize_pair_code(s)) for s in spellings} == {
        hash_secret("K7M4QX2P")
    }


def test_five_wrong_guesses_lock_only_that_identity() -> None:
    clock = Clock()
    limiter = GuessLimiter(clock)
    for _ in range(4):
        limiter.failed(ALICE)
    assert not limiter.blocked(ALICE)

    limiter.failed(ALICE)

    assert limiter.blocked(ALICE)
    assert not limiter.blocked(Identity("bot", "g1", "alice"))
    clock.now += timedelta(minutes=10) - timedelta(seconds=1)
    assert limiter.blocked(ALICE)
    clock.now += timedelta(seconds=1)
    assert not limiter.blocked(ALICE)
    # 锁定过后重新计数
    limiter.failed(ALICE)
    assert not limiter.blocked(ALICE)


def test_guesses_outside_the_window_do_not_count() -> None:
    clock = Clock()
    limiter = GuessLimiter(clock)
    for _ in range(4):
        limiter.failed(ALICE)
    clock.now += timedelta(minutes=10)
    limiter.failed(ALICE)
    assert not limiter.blocked(ALICE)

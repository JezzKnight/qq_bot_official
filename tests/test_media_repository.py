"""媒体资产仓库的针对性测试，使用真实隔离 PostgreSQL。"""

from __future__ import annotations

from qq_bot.memory.media_repository import (
    claim_asset,
    complete_asset,
    fail_asset,
    get_asset,
    late_media_notes,
    mark_media_summarized,
    message_media_notes,
    register_asset,
)


async def _make_message(
    db,
    *,
    group_id: int | str | None = None,
    sender_id: int | str = 1001,
    content: str = "看这个",
) -> int:
    sender_key = str(sender_id)
    if group_id is None:
        thread_id = await db.fetchval(
            """
            INSERT INTO threads (kind, user_id)
            VALUES ('private', $1)
            RETURNING id
            """,
            sender_key,
        )
        return await db.fetchval(
            """
            INSERT INTO messages
                (thread_id, sender_id, role, content, speaker_kind)
            VALUES ($1, $2, 'user', $3, 'human')
            RETURNING id
            """,
            thread_id,
            sender_key,
            content,
        )
    group_key = str(group_id)
    thread_id = await db.fetchval(
        """
        INSERT INTO threads (kind, group_id, user_id)
        VALUES ('group_member', $1, $2)
        RETURNING id
        """,
        group_key,
        sender_key,
    )
    return await db.fetchval(
        """
        INSERT INTO messages
            (thread_id, group_id, sender_id, role, content,
             speaker_kind, observed_at)
        VALUES ($1, $2, $3, 'user', $4, 'human', now())
        RETURNING id
        """,
        thread_id,
        group_key,
        sender_key,
        content,
    )


def _analysis() -> dict:
    return {
        "name": "惊讶猫",
        "is_sticker": True,
        "reusable": True,
        "visual_summary": "一只惊讶的猫",
        "initial_meaning": "表示震惊",
        "possible_uses": ["表达惊讶", "回应离谱消息"],
        "ocr": "WOW",
        "tags": ["cat"],
    }


async def test_register_asset_is_idempotent_and_mapping_never_overwritten(db) -> None:
    message_id = await _make_message(db)
    sha_a = "1" * 64
    sha_b = "2" * 64

    first = await register_asset(
        db,
        message_id=message_id,
        attachment_index=0,
        sha256=sha_a,
        path="media/a.png",
    )
    assert first["asset_sha256"] == sha_a
    assert first["sha256"] == sha_a
    assert first["path"] == "media/a.png"

    repeated = await register_asset(
        db,
        message_id=message_id,
        attachment_index=0,
        sha256=sha_a,
        path="media/other.png",
    )
    assert repeated["asset_sha256"] == sha_a
    assert repeated["path"] == "media/a.png"

    conflicting = await register_asset(
        db,
        message_id=message_id,
        attachment_index=0,
        sha256=sha_b,
        path="media/b.png",
    )
    assert conflicting["asset_sha256"] == sha_a
    assert await db.fetchval("SELECT count(*) FROM media_assets") == 1

    mapping = await db.fetchval(
        """
        SELECT asset_sha256
          FROM message_media
         WHERE message_id = $1 AND attachment_index = 0
        """,
        message_id,
    )
    assert mapping == sha_a

    asset = await get_asset(db, sha_a)
    assert asset is not None
    assert asset["path"] == "media/a.png"
    assert asset["status"] == "pending"
    assert asset["analysis_version"] == 0
    assert asset["attempts"] == 0


async def test_claim_lease_retry_and_max_attempts(db) -> None:
    message_id = await _make_message(db, group_id=2001)
    sha = "a" * 64
    await register_asset(
        db,
        message_id=message_id,
        attachment_index=0,
        sha256=sha,
        path="media/a.png",
    )

    first = await claim_asset(db)
    assert first is not None
    assert first["sha256"] == sha
    assert first["status"] == "processing"
    assert first["attempts"] == 1
    assert len(first["claim_id"]) == 32
    assert first["lease_until"] is not None

    assert await claim_asset(db) is None

    await db.execute(
        """
        UPDATE media_assets
           SET lease_until = now() - interval '1 minute'
         WHERE sha256 = $1
        """,
        sha,
    )
    second = await claim_asset(db, sha256=sha)
    assert second is not None
    assert second["attempts"] == 2

    await db.execute(
        """
        UPDATE media_assets
           SET lease_until = now() - interval '1 minute'
         WHERE sha256 = $1
        """,
        sha,
    )
    third = await claim_asset(db, sha256=sha)
    assert third is not None
    assert third["attempts"] == 3

    await db.execute(
        """
        UPDATE media_assets
           SET lease_until = now() - interval '1 minute'
         WHERE sha256 = $1
        """,
        sha,
    )
    assert await claim_asset(db, sha256=sha) is None
    terminal = await get_asset(db, sha)
    assert terminal is not None
    assert terminal["status"] == "failed"
    assert terminal["claim_id"] is None
    assert terminal["lease_until"] is None


async def test_complete_publishes_sticker_and_notes(db) -> None:  # noqa: PLR0915
    group_id = 3001
    message_id = await _make_message(
        db,
        group_id=group_id,
        sender_id=42,
        content="这张图很好笑",
    )
    sha = "b" * 64
    path = "media/original-cat.png"
    await register_asset(
        db,
        message_id=message_id,
        attachment_index=0,
        sha256=sha,
        path=path,
    )
    claimed = await claim_asset(db, sha256=sha)
    assert claimed is not None
    analysis = _analysis()

    assert not await complete_asset(
        db,
        sha256=sha,
        claim_id="wrong",
        mime="image/png",
        width=120,
        height=80,
        frame_count=1,
        duration_ms=0,
        analysis=analysis,
    )
    assert await complete_asset(
        db,
        sha256=sha,
        claim_id=claimed["claim_id"],
        mime="image/png",
        width=120,
        height=80,
        frame_count=1,
        duration_ms=0,
        analysis=analysis,
    )

    asset = await get_asset(db, sha)
    assert asset is not None
    assert asset["status"] == "completed"
    assert asset["analysis_version"] == 1
    assert asset["claim_id"] is None
    assert asset["lease_until"] is None
    assert asset["mime"] == "image/png"
    assert asset["width"] == 120
    assert asset["height"] == 80
    assert asset["frame_count"] == 1
    assert asset["duration_ms"] == 0
    assert asset["analysis"] == analysis

    sticker = await db.fetchrow(
        """
        SELECT id, path, name, tags, description, source
          FROM stickers
         WHERE sha256 = $1
        """,
        sha,
    )
    assert sticker is not None
    assert sticker["source"] == "collected"
    assert sticker["path"] == path
    assert sticker["name"] == "惊讶猫"
    assert "cat" in sticker["tags"]
    assert "表达惊讶" in sticker["tags"]
    assert "一只惊讶的猫" in sticker["description"]
    assert "回应离谱消息" in sticker["description"]

    assert not await complete_asset(
        db,
        sha256=sha,
        claim_id=claimed["claim_id"],
        mime="image/png",
        width=120,
        height=80,
        frame_count=1,
        duration_ms=0,
        analysis=analysis,
    )

    notes = await message_media_notes(db, [message_id])
    assert len(notes[message_id]) == 1
    note = notes[message_id][0]
    assert note["attachment_index"] == 0
    assert note["asset_sha256"] == sha
    assert note["sticker_id"] == sticker["id"]
    assert note["kind"] == "image"
    assert note["mime"] == "image/png"
    assert note["analysis_status"] == "completed"
    assert note["analysis_version"] == 1
    assert note["visual_summary"] == "一只惊讶的猫"
    assert note["initial_meaning"] == "表示震惊"
    assert note["possible_uses"] == ["表达惊讶", "回应离谱消息"]
    assert note["ocr"] == "WOW"
    assert note["duration_ms"] == 0
    assert "path" not in note and "url" not in note

    late = await late_media_notes(db, str(group_id), message_id)
    assert len(late) == 1
    assert late[0]["message_id"] == message_id
    assert late[0]["sender_id"] == "42"
    assert late[0]["content"] == "这张图很好笑"
    assert late[0]["observed_at"] is not None
    assert late[0]["asset_sha256"] == sha

    assert await mark_media_summarized(db, [(message_id, 0, 2)]) == 0
    assert len(await late_media_notes(db, str(group_id), message_id)) == 1
    assert await mark_media_summarized(db, [(message_id, 0, 1)]) == 1
    assert await late_media_notes(db, str(group_id), message_id) == []
    assert await mark_media_summarized(db, [(message_id, 0, 1)]) == 0


async def test_complete_preserves_manual_sticker_same_sha(db) -> None:
    message_id = await _make_message(db, group_id=4001)
    sha = "c" * 64
    manual_id = await db.fetchval(
        """
        INSERT INTO stickers (sha256, path, name, tags, description)
        VALUES ($1, 'manual/manual.png', 'manual_cat',
                ARRAY['manual'], '人工维护')
        RETURNING id
        """,
        sha,
    )
    await register_asset(
        db,
        message_id=message_id,
        attachment_index=0,
        sha256=sha,
        path="media/c.png",
    )
    claimed = await claim_asset(db, sha256=sha)
    assert claimed is not None

    assert await complete_asset(
        db,
        sha256=sha,
        claim_id=claimed["claim_id"],
        mime="image/png",
        width=10,
        height=10,
        frame_count=1,
        duration_ms=0,
        analysis=_analysis(),
    )
    rows = await db.fetch(
        """
        SELECT id, path, name, source
          FROM stickers
         WHERE sha256 = $1
        """,
        sha,
    )
    assert len(rows) == 1
    assert rows[0]["id"] == manual_id
    assert rows[0]["path"] == "manual/manual.png"
    assert rows[0]["name"] == "manual_cat"
    assert rows[0]["source"] == "manual"


async def test_private_observation_does_not_publish_sticker(db) -> None:
    message_id = await _make_message(db, group_id=None)
    sha = "d" * 64
    await register_asset(
        db,
        message_id=message_id,
        attachment_index=0,
        sha256=sha,
        path="media/d.png",
    )
    claimed = await claim_asset(db, sha256=sha)
    assert claimed is not None
    assert await complete_asset(
        db,
        sha256=sha,
        claim_id=claimed["claim_id"],
        mime="image/png",
        width=10,
        height=10,
        frame_count=1,
        duration_ms=0,
        analysis=_analysis(),
    )
    assert await db.fetchval(
        "SELECT count(*) FROM stickers WHERE sha256=$1", sha
    ) == 0
    notes = await message_media_notes(db, [message_id])
    assert notes[message_id][0]["sticker_id"] is None


async def test_fail_asset_owner_backoff_and_terminal_attempt(db) -> None:
    message_id = await _make_message(db, group_id=5001)
    sha = "e" * 64
    await register_asset(
        db,
        message_id=message_id,
        attachment_index=0,
        sha256=sha,
        path="media/e.png",
    )

    first = await claim_asset(db, sha256=sha)
    assert first is not None
    assert not await fail_asset(db, sha256=sha, claim_id="wrong", error="bad")
    assert await fail_asset(db, sha256=sha, claim_id=first["claim_id"], error="boom")
    failed = await get_asset(db, sha)
    assert failed is not None
    assert failed["status"] == "failed"
    assert failed["attempts"] == 1
    assert failed["claim_id"] is None
    assert failed["error"] == "boom"
    assert failed["retry_at"] is not None
    assert await claim_asset(db, sha256=sha) is None

    notes = await message_media_notes(db, [message_id])
    assert notes[message_id][0]["analysis_status"] == "failed"
    assert notes[message_id][0]["sticker_id"] is None

    await db.execute(
        """
        UPDATE media_assets
           SET retry_at = now() - interval '1 second'
         WHERE sha256 = $1
        """,
        sha,
    )
    second = await claim_asset(db, sha256=sha)
    assert second is not None and second["attempts"] == 2
    assert await fail_asset(
        db, sha256=sha, claim_id=second["claim_id"], error="again"
    )

    await db.execute(
        """
        UPDATE media_assets
           SET retry_at = now() - interval '1 second'
         WHERE sha256 = $1
        """,
        sha,
    )
    third = await claim_asset(db, sha256=sha)
    assert third is not None and third["attempts"] == 3
    assert await fail_asset(
        db, sha256=sha, claim_id=third["claim_id"], error="last"
    )
    terminal = await get_asset(db, sha)
    assert terminal is not None
    assert terminal["status"] == "failed"
    assert terminal["retry_at"] is None

    await db.execute(
        """
        UPDATE media_assets
           SET retry_at = now() - interval '1 second'
         WHERE sha256 = $1
        """,
        sha,
    )
    assert await claim_asset(db, sha256=sha) is None


async def test_sticker_name_collision_uses_stable_hash_suffix(db) -> None:
    sha_a = "a" * 64
    sha_b = "b" * 64
    for index, sha in enumerate((sha_a, sha_b), start=1):
        message_id = await _make_message(db, group_id=6000 + index)
        await register_asset(
            db,
            message_id=message_id,
            attachment_index=0,
            sha256=sha,
            path=f"media/{index}.png",
        )
        claimed = await claim_asset(db, sha256=sha)
        assert claimed is not None
        assert await complete_asset(
            db,
            sha256=sha,
            claim_id=claimed["claim_id"],
            mime="image/png",
            width=10,
            height=10,
            frame_count=1,
            duration_ms=0,
            analysis=_analysis(),
        )

    names = [
        row["name"]
        for row in await db.fetch(
            """
            SELECT name
              FROM stickers
             WHERE sha256 = ANY($1::text[])
             ORDER BY id
            """,
            [sha_a, sha_b],
        )
    ]
    assert names == ["惊讶猫", f"惊讶猫_{sha_b[:8]}"]


async def test_late_media_notes_accepts_nonnumeric_group_id(db) -> None:
    group_id = "group-openid-9001"
    message_id = await _make_message(
        db,
        group_id=group_id,
        sender_id="user-openid-42",
        content="表情",
    )
    sha = "f" * 64
    await register_asset(
        db,
        message_id=message_id,
        attachment_index=0,
        sha256=sha,
        path="media/f.png",
    )
    claimed = await claim_asset(db, sha256=sha)
    assert claimed is not None
    assert await complete_asset(
        db,
        sha256=sha,
        claim_id=claimed["claim_id"],
        mime="image/png",
        width=10,
        height=10,
        frame_count=1,
        duration_ms=0,
        analysis=_analysis(),
    )

    late = await late_media_notes(db, group_id, message_id)
    assert len(late) == 1
    assert late[0]["message_id"] == message_id
    assert late[0]["sender_id"] == "user-openid-42"
    assert late[0]["content"] == "表情"
    assert await late_media_notes(db, f"{group_id}-other", message_id) == []


async def test_non_boolean_publication_flags_do_not_publish(db) -> None:
    message_id = await _make_message(db, group_id=7001)
    sha = "9" * 64
    await register_asset(
        db,
        message_id=message_id,
        attachment_index=0,
        sha256=sha,
        path="media/9.png",
    )
    claimed = await claim_asset(db, sha256=sha)
    assert claimed is not None
    analysis = {**_analysis(), "is_sticker": "yes", "reusable": 1}
    assert await complete_asset(
        db,
        sha256=sha,
        claim_id=claimed["claim_id"],
        mime="image/png",
        width=10,
        height=10,
        frame_count=1,
        duration_ms=0,
        analysis=analysis,
    )
    published = await db.fetchval(
        "SELECT count(*) FROM stickers WHERE sha256=$1", sha
    )
    assert published == 0

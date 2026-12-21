"""Capture the observed group history and QQ-confirmed replies for explicit mentions."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qq_bot.platform.qqbot.incoming import is_group_trigger

if TYPE_CHECKING:
    from collections.abc import Iterator

    from nonebot.adapters.qq import GroupMessageCreateEvent
    from nonebot.adapters.qq.models.qq import PostGroupMessagesReturn


logger = logging.getLogger(__name__)
HISTORY_SIZE = 30
MAX_GROUPS = 256
QUOTE_MESSAGE_TYPE = 103


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_explicit_mention(event: GroupMessageCreateEvent) -> bool:
    if event.author.bot or not is_group_trigger(event):
        return False
    if (
        event.__type__ == "GROUP_AT_MESSAGE_CREATE"
        or event.message_type != QUOTE_MESSAGE_TYPE
    ):
        return True
    # QQ adds an automatic mention for a quote. The adapter removes it before
    # preserving original_message, so only a remaining mention counts here.
    return any(
        segment.type == "mention_user" and segment.data.get("is_bot")
        for segment in getattr(event, "original_message", ())
    )


def _event_message(event: GroupMessageCreateEvent, *, direct_mention: bool) -> dict:
    author = event.author
    quoted = getattr(event, "reply", None)
    message = event.get_message()
    return {
        "message_id": event.id,
        "speaker_id": author.member_openid,
        "speaker_kind": "bot" if author.bot else "member",
        "display_name": author.username,
        "observed_at": _now(),
        "platform_timestamp": event.timestamp,
        "text": message.extract_plain_text(),
        "media_types": [
            segment.type
            for segment in message
            if segment.type in {"image", "video", "audio", "file", "ark"}
        ],
        "mentions": [
            member_id
            for mention in (event.mentions or [])
            if (member_id := getattr(mention, "member_openid", None))
        ],
        "mentions_bot": direct_mention,
        "quoted_message": (
            {
                "message_id": getattr(quoted, "id", None),
                "platform_index": getattr(quoted, "msg_idx", None),
                "text": getattr(quoted, "content", None),
            }
            if quoted is not None
            else None
        ),
    }


def _sent_message(
    bot_id: str, data: dict[str, Any], result: PostGroupMessagesReturn
) -> dict:
    markdown = data.get("markdown")
    reference = data.get("message_reference")
    return {
        "message_id": result.id,
        "speaker_id": bot_id,
        "speaker_kind": "bot",
        "observed_at": _now(),
        "platform_timestamp": result.timestamp.isoformat()
        if result.timestamp
        else None,
        "text": getattr(markdown, "content", None) or data.get("content") or "",
        "message_type": data.get("msg_type"),
        "media_types": ["media"] if data.get("media") is not None else [],
        "reference_message_id": getattr(reference, "message_id", None),
        "passive_message_id": data.get("msg_id"),
    }


@dataclass(slots=True)
class AtSample:
    path: Path
    group_key: tuple[str, str]
    payload: dict[str, Any]

    def _write(self, *, create: bool) -> bool:
        temp_path = None
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent, delete=False
            ) as stream:
                temp_path = Path(stream.name)
                json.dump(self.payload, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
            if create:
                os.link(temp_path, self.path)
            else:
                temp_path.replace(self.path)
        except FileExistsError:
            if not create:
                logger.warning("QQ @ 采样写入遇到文件冲突")
            return False
        except OSError as exc:
            logger.warning("QQ @ 采样写入失败 error=%s", type(exc).__name__)
            return False
        finally:
            if temp_path is not None:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("QQ @ 采样临时文件清理失败")
        return True

    def create(self) -> bool:
        return self._write(create=True)

    def add_reply(self, message: dict) -> None:
        replies = self.payload["replies"]
        message_id = message["message_id"]
        if not message_id or not any(
            reply["message_id"] == message_id for reply in replies
        ):
            replies.append(message)
        self._write(create=False)

    def attach_perception(self, data: dict[str, Any]) -> None:
        """Attach optional per-turn diagnostics without changing sample v1."""
        history = self.payload.get("perception")
        if not isinstance(history, list):
            history = []
            self.payload["perception"] = history
        history.append(data)
        self._write(create=False)


_active_sample: ContextVar[AtSample | None] = ContextVar("qq_at_sample", default=None)


def add_turn_perception(data: dict[str, Any]) -> None:
    """Record diagnostics for the currently active explicit-@ sample."""
    sample = _active_sample.get()
    if sample is not None:
        sample.attach_perception(data)


@contextmanager
def recording_replies(sample: AtSample | None) -> Iterator[None]:
    token = _active_sample.set(sample)
    try:
        yield
    finally:
        _active_sample.reset(token)


class AtReplaySampler:
    def __init__(self, directory: Path, *, full_group_messages: bool) -> None:
        self.directory = directory
        self.full_group_messages = full_group_messages
        self._groups: OrderedDict[tuple[str, str], deque[dict]] = OrderedDict()

    def _window(self, group_key: tuple[str, str]) -> deque[dict]:
        if group_key not in self._groups:
            self._groups[group_key] = deque(maxlen=HISTORY_SIZE)
            if len(self._groups) > MAX_GROUPS:
                self._groups.popitem(last=False)
        self._groups.move_to_end(group_key)
        return self._groups[group_key]

    def receive(self, bot_id: str, event: GroupMessageCreateEvent) -> AtSample | None:
        if not event.group_openid or not event.id:
            return None
        group_key = (bot_id, event.group_openid)
        window = self._window(group_key)
        if any(item["message_id"] == event.id for item in window):
            return None

        direct_mention = _is_explicit_mention(event)
        message = _event_message(event, direct_mention=direct_mention)
        # Freeze the preceding window before adding the trigger.
        history = list(window) if direct_mention else []
        window.append(message)
        if not direct_mention:
            return None

        key = json.dumps([*group_key, event.id], separators=(",", ":"))
        filename = hashlib.sha256(key.encode()).hexdigest() + ".json"
        sample = AtSample(
            path=self.directory / filename,
            group_key=group_key,
            payload={
                "version": 1,
                "bot_id": bot_id,
                "group_id": event.group_openid,
                "full_group_messages_configured": self.full_group_messages,
                "trigger": message,
                "history": history,
                "replies": [],
            },
        )
        return sample if sample.create() else None

    def sent(
        self, bot_id: str, data: dict[str, Any], result: PostGroupMessagesReturn
    ) -> None:
        group_id = data.get("group_openid")
        if not group_id:
            return
        group_key = (bot_id, group_id)
        message = _sent_message(bot_id, data, result)
        window = self._window(group_key)
        if not result.id or not any(item["message_id"] == result.id for item in window):
            window.append(message)
        sample = _active_sample.get()
        if sample is not None and sample.group_key == group_key:
            sample.add_reply(message)

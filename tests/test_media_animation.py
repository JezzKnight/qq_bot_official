from __future__ import annotations

import asyncio
import json
from io import BytesIO

import httpx
import pytest
from PIL import Image

from qq_bot.ai.types import ChatResponse, ModelRequestError
from qq_bot.media import analysis
from qq_bot.media import download as download_module
from qq_bot.media.animation import PreparedMedia, prepare_media


def _gif_bytes(colors: list[tuple[int, int, int]], durations: list[int]) -> bytes:
    images = [Image.new("RGB", (160, 90), color) for color in colors]
    buffer = BytesIO()
    images[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=durations,
        loop=0,
        disposal=2,
    )
    return buffer.getvalue()


def _png_bytes() -> bytes:
    image = Image.new("RGBA", (100, 50), (220, 30, 40, 128))
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_four_frame_variable_duration_gif_prepares_all_frames() -> None:
    colors = [
        (220, 40, 40),
        (40, 200, 60),
        (40, 80, 220),
        (230, 210, 40),
    ]
    durations = [100, 200, 300, 400]
    original = _gif_bytes(colors, durations)
    original_copy = bytes(original)

    prepared = prepare_media(original, default_frames=4, max_frames=8)

    assert original == original_copy
    assert isinstance(prepared, PreparedMedia)
    assert prepared.mime == "image/gif"
    assert prepared.frame_count == 4
    assert prepared.duration_ms == sum(durations)
    assert prepared.width == 160
    assert prepared.height == 90
    assert len(prepared.frames) == 4
    assert prepared.frames[0].timestamp == pytest.approx(0.0)
    assert prepared.frames[-1].timestamp == pytest.approx(0.6)
    for frame in prepared.frames:
        assert frame.jpeg.startswith(b"\xff\xd8")


def test_static_png_returns_one_white_backed_jpeg_without_upscaling() -> None:
    prepared = prepare_media(_png_bytes(), frame_width=768)

    assert prepared.mime == "image/png"
    assert prepared.frame_count == 1
    assert prepared.duration_ms == 0
    assert prepared.width == 100
    assert prepared.height == 50
    assert len(prepared.frames) == 1
    assert prepared.frames[0].timestamp == 0.0
    assert prepared.frames[0].jpeg.startswith(b"\xff\xd8")

    decoded = Image.open(BytesIO(prepared.frames[0].jpeg)).convert("RGB")
    red, green, blue = decoded.getpixel((50, 25))
    # RGBA (220, 30, 40, 128) 铺白后应接近 (238, 143, 148)。
    assert red > green
    assert green > 100
    assert blue > 100


def test_animation_frame_count_and_dimensions_are_bounded() -> None:
    colors = [(240, 20, 20) if index % 2 == 0 else (20, 40, 240) for index in range(40)]
    original = _gif_bytes(colors, [80] * len(colors))

    prepared = prepare_media(
        original,
        default_frames=4,
        max_frames=8,
        frame_width=64,
    )

    assert prepared.frame_count == len(colors)
    assert len(prepared.frames) <= 8
    assert len(prepared.frames) >= 2
    assert prepared.width <= 64
    assert prepared.height <= 64
    assert prepared.frames[0].timestamp == pytest.approx(0.0)
    assert prepared.frames[-1].timestamp > prepared.frames[0].timestamp
    assert all(frame.jpeg.startswith(b"\xff\xd8") for frame in prepared.frames)


def test_animation_can_be_limited_to_one_frame() -> None:
    original = _gif_bytes([(255, 0, 0), (0, 0, 255)], [100, 100])
    prepared = prepare_media(original, default_frames=1, max_frames=1)
    assert prepared.frame_count == 2
    assert len(prepared.frames) == 1


@pytest.mark.parametrize(
    ("status", "max_bytes", "accepted"),
    [(200, 32_768, True), (206, 32_768, False), (200, 16, False)],
)
async def test_original_download_preserves_complete_gif(
    monkeypatch: pytest.MonkeyPatch, *, status: int, max_bytes: int, accepted: bool
) -> None:
    original = _gif_bytes([(255, 0, 0), (0, 0, 255)], [100, 100])
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(status, content=original)
    )
    client = httpx.AsyncClient
    monkeypatch.setattr(download_module, "is_safe_public_url", lambda _url: True)
    monkeypatch.setattr(
        download_module.httpx,
        "AsyncClient",
        lambda **kwargs: client(transport=transport, **kwargs),
    )
    result = await download_module.download_original(
        "https://example.com/animation.gif", max_bytes=max_bytes
    )
    assert result == (original if accepted else None)


class _FakeClient:
    def __init__(self, content: str | None, *, error: str | None = None) -> None:
        self.content = content
        self.error = error
        self.calls: list[dict] = []

    async def chat(self, **kwargs) -> ChatResponse:
        self.calls.append(kwargs)
        return ChatResponse(
            content=self.content,
            error=self.error,
            prompt_tokens=123,
            completion_tokens=45,
            cached_tokens=7,
        )


def _fake_prepared() -> PreparedMedia:
    return prepare_media(_gif_bytes([(220, 0, 0), (0, 200, 0)], [100, 200]))


def test_analyze_media_uses_one_fenced_json_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = {
        "is_sticker": True,
        "reusable": True,
        "name": "抽象红绿闪动",
        "visual_summary": "红绿两帧快速切换。",
        "ocr": "",
        "possible_uses": ["表示突然变脸", "表示状态切换"],
        "tags": ["抽象", "动图"],
        "uncertainty": "具体梗来源不明",
        "initial_meaning": "  一眼  像状态切换  ",
    }
    client = _FakeClient(
        "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    )
    calls = 0

    async def fake_get_vision_client():
        nonlocal calls
        calls += 1
        return client, "provider-vision-model"

    monkeypatch.setattr(analysis, "get_vision_client", fake_get_vision_client)

    prepared = _fake_prepared()
    result = asyncio.run(analysis.analyze_media(prepared, context="群友说这是整活图"))

    assert calls == 1
    assert len(client.calls) == 1
    call = client.calls[0]
    assert call["model"] == "provider-vision-model"
    assert len(call["messages"]) == 2
    user_message = call["messages"][1]
    assert len(user_message.images or []) == len(prepared.frames)
    assert all(image.mine_type == "image/jpeg" for image in user_message.images or [])
    assert "每帧起始时间（毫秒）" in (user_message.content or "")
    assert "群友说这是整活图" in (user_message.content or "")

    assert result["name"] == "抽象红绿闪动"
    assert result["possible_uses"] == ["表示突然变脸", "表示状态切换"]
    assert result["initial_meaning"] == "一眼 像状态切换"
    assert result["usage"] == {
        "prompt_tokens": 123,
        "completion_tokens": 45,
        "cached_tokens": 7,
        "model": "provider-vision-model",
    }


def test_analyze_media_rejects_invalid_json_without_extra_model_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient("不是 JSON")

    async def fake_get_vision_client():
        return client, "provider-vision-model"

    monkeypatch.setattr(analysis, "get_vision_client", fake_get_vision_client)

    with pytest.raises(ModelRequestError):
        asyncio.run(analysis.analyze_media(_fake_prepared()))
    assert len(client.calls) == 1


def test_analyze_media_rejects_missing_required_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient(json.dumps({"is_sticker": True, "reusable": True}))

    async def fake_get_vision_client():
        return client, "provider-vision-model"

    monkeypatch.setattr(analysis, "get_vision_client", fake_get_vision_client)

    with pytest.raises(ModelRequestError):
        asyncio.run(analysis.analyze_media(_fake_prepared()))
    assert len(client.calls) == 1

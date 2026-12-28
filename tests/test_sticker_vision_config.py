"""后台图片采集的识图配置（STICKER_VISION_*）与回复时识图（VISION_*）互相独立。"""

from unittest.mock import AsyncMock, Mock

import pytest

from qq_bot.media import analysis
from qq_bot.services import client_factory

_KEYS = ("BASE_URL", "API_KEY", "MODEL")


def _set(monkeypatch, prefix, **values):
    for key in _KEYS:
        monkeypatch.setenv(f"{prefix}_{key}", values.get(key, ""))


def _full(monkeypatch, prefix, name):
    _set(
        monkeypatch,
        prefix,
        BASE_URL=f"https://{name}.example/v1/",
        API_KEY=f"{name}-key",
        MODEL=f"{name}-model",
    )


@pytest.fixture
def gateway(monkeypatch):
    fake = Mock()
    monkeypatch.setattr(client_factory, "_gateway", fake)
    return fake


async def test_empty_sticker_config_falls_back_to_vision(monkeypatch, gateway):
    _full(monkeypatch, "VISION", "shared")
    _set(monkeypatch, "STICKER_VISION")
    assert client_factory.sticker_vision_configured()
    assert client_factory.sticker_vision_config_error() is None
    _, model = await client_factory.get_sticker_vision_client()
    assert model == "shared-model"
    assert gateway.get_client.call_args.args == (
        "https://shared.example/v1",
        "shared-key",
    )


@pytest.mark.parametrize("vision_set", [True, False])
async def test_full_sticker_config_is_used_on_its_own(monkeypatch, gateway, vision_set):
    _set(monkeypatch, "VISION")
    if vision_set:
        _full(monkeypatch, "VISION", "shared")
    _full(monkeypatch, "STICKER_VISION", "sticker")
    assert client_factory.sticker_vision_configured()
    assert client_factory.vision_configured() is vision_set
    _, model = await client_factory.get_sticker_vision_client()
    assert model == "sticker-model"
    assert gateway.get_client.call_args.args == (
        "https://sticker.example/v1",
        "sticker-key",
    )
    if vision_set:
        _, model = await client_factory.get_vision_client()
        assert model == "shared-model"


@pytest.mark.parametrize("missing", _KEYS)
async def test_partial_sticker_config_is_an_error_without_mixing(
    monkeypatch, gateway, missing
):
    _full(monkeypatch, "VISION", "shared")
    _full(monkeypatch, "STICKER_VISION", "sticker")
    monkeypatch.setenv(f"STICKER_VISION_{missing}", "  ")
    assert not client_factory.sticker_vision_configured()
    error = client_factory.sticker_vision_config_error()
    assert error is not None
    assert f"STICKER_VISION_{missing}" in error
    assert "sticker-key" not in error
    with pytest.raises(RuntimeError, match=f"STICKER_VISION_{missing}"):
        await client_factory.get_sticker_vision_client()
    gateway.get_client.assert_not_called()


@pytest.mark.parametrize(
    "url", ["https://x.example/v1/chat/completions", "ftp://x.example/v1"]
)
async def test_sticker_base_url_is_validated(monkeypatch, gateway, url):
    _full(monkeypatch, "STICKER_VISION", "sticker")
    monkeypatch.setenv("STICKER_VISION_BASE_URL", url)
    with pytest.raises(RuntimeError, match="STICKER_VISION_BASE_URL"):
        await client_factory.get_sticker_vision_client()
    error = client_factory.sticker_vision_config_error()
    assert error is not None
    assert "STICKER_VISION_BASE_URL" in error
    gateway.get_client.assert_not_called()


@pytest.mark.parametrize("sticker", [True, False])
async def test_analyze_media_picks_client_by_purpose(monkeypatch, sticker):
    picked = AsyncMock(side_effect=LookupError("picked"))
    other = AsyncMock(side_effect=AssertionError("用错了配置"))
    monkeypatch.setattr(
        analysis, "get_sticker_vision_client", picked if sticker else other
    )
    monkeypatch.setattr(analysis, "get_vision_client", other if sticker else picked)
    with pytest.raises(LookupError):
        await analysis.analyze_media(Mock(), sticker=sticker)

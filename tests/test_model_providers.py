"""model.yaml 多供应商配置护栏：一份 yaml 里混多家端点，最容易配错名、漏密钥。"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from qq_bot.ai.model_registry import ModelRegistry, load_registry

if TYPE_CHECKING:
    import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CONFIG = _REPO_ROOT / "config" / "model.yaml"

# 展示名前缀 → (端点, 密钥环境变量)：前缀是给人看的，必须和配置对得上
_PREFIXES = {
    "sf-": ("https://api.siliconflow.cn/v1", "SILICONFLOW_API_KEY"),
    "oc-": ("https://opencode.ai/inference/openai/v1", "OPENCODE_API_KEY"),
    "ocg-": ("https://opencode.ai/inference/go/v1", "OPENCODE_API_KEY"),
}


def _registry() -> ModelRegistry:
    return load_registry(_CONFIG)


def test_every_model_declares_key_env_and_https_endpoint() -> None:
    registry = _registry()
    for name in registry.names():
        spec = registry.get(name)
        assert spec is not None
        assert spec.api_key_env, f"{name} 未声明 api_key_env"
        assert spec.base_url.startswith("https://"), f"{name} 端点必须是 https"
        assert " " not in spec.provider_model, f"{name} 的 model 字段含空格"


def test_default_model_exists() -> None:
    registry = _registry()
    assert registry.default_model_name in registry.names()


def test_provider_prefix_matches_endpoint_and_key() -> None:
    registry = _registry()
    for prefix, (base_url, key_env) in _PREFIXES.items():
        names = [n for n in registry.names() if n.startswith(prefix)]
        assert names, f"缺少 {prefix} 开头的模型"
        for name in names:
            spec = registry.get(name)
            assert spec is not None
            assert spec.base_url == base_url, f"{name} 端点写错"
            assert spec.api_key_env == key_env, f"{name} 密钥环境变量写错"


def test_siliconflow_keeps_vendor_prefixed_model_id() -> None:
    """硅基流动的 model 字段带厂商前缀，不能被展示名顺手覆盖掉。"""
    registry = _registry()
    spec = registry.get("sf-deepseek-v41-flash")
    assert spec is not None
    assert spec.provider_model == "deepseek-ai/DeepSeek-V4.1-Flash"
    # 展示名与平台字段不同名，两条路都要能解析回同一条配置
    assert registry.resolve("deepseek-ai/DeepSeek-V4.1-Flash") is spec


def test_is_configured_follows_api_key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """/model 切到没配密钥的模型时要能提前拦住。"""
    registry = _registry()
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    assert not registry.is_configured("sf-glm-5.3-flash")

    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-test")
    assert registry.is_configured("sf-glm-5.3-flash")

    assert not registry.is_configured("没有这个模型")

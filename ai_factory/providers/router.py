import os
from dataclasses import dataclass
from typing import Optional

from ai_factory.providers.base import BaseLLMProvider


@dataclass
class ModelRouteConfig:
    """FinOps-aware model routing configuration per factory role."""

    builder_provider: str = "gemini"
    reviewer_provider: str = "gemini"
    builder_model: Optional[str] = None
    reviewer_model: Optional[str] = None


class ModelRouter:
    """Routes factory roles (builder vs. blind reviewer) to appropriate model tiers."""

    DEFAULT_MODELS = {
        ("gemini", "fast"): "gemini-3.1-flash-lite",
        ("gemini", "builder"): "gemini-3.1-flash-lite",
        ("gemini", "reviewer"): "gemini-3.8-flash",
        ("claude", "fast"): "claude-3-5-haiku-20241022",
        ("claude", "builder"): "claude-3-5-sonnet-20241022",
        ("claude", "reviewer"): "claude-3-5-sonnet-20241022",
    }

    @classmethod
    def resolve_model(cls, provider_name: str, role: str, override: Optional[str] = None) -> str:
        if override:
            return override
        env_key = f"AI_FACTORY_{role.upper()}_MODEL"
        if os.getenv(env_key):
            return os.environ[env_key]
        return cls.DEFAULT_MODELS.get((provider_name, role), cls.DEFAULT_MODELS[("gemini", "builder")])

    @classmethod
    def build_provider(cls, provider_name: str, role: str = "builder", model_override: Optional[str] = None) -> BaseLLMProvider:
        model = cls.resolve_model(provider_name, role, override=model_override)
        if provider_name == "claude":
            from ai_factory.providers.anthropic_provider import AnthropicProvider
            return AnthropicProvider(model=model)
        from ai_factory.providers.gemini_provider import GeminiProvider
        return GeminiProvider(model=model)

"""Provider factory: env se decide hota hai kaunsa model chalega."""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import Message, ModelError, ModelReply, Provider, ToolCall
from .gemini import GeminiProvider
from .mock import MockProvider
from .nvidia import NvidiaProvider
from .openrouter import OpenRouterProvider

if TYPE_CHECKING:  # pragma: no cover
    from ..config import Config

__all__ = [
    "Message",
    "ModelError",
    "ModelReply",
    "Provider",
    "ToolCall",
    "GeminiProvider",
    "NvidiaProvider",
    "OpenRouterProvider",
    "MockProvider",
    "build_provider",
]


def build_provider(config: "Config") -> Provider:
    """config.model_provider ke hisaab se provider banao.

    Key missing ho to ModelError - message me saaf likha hota hai kya karna hai.
    """
    # MODEL_PROVIDER=auto ho to jo key mili hai wahi chalti hai (order config me).
    provider = config.resolved_provider
    if not provider:
        raise ModelError(
            "Koi model key nahi mili. MODEL_PROVIDER=auto hai, isliye NVIDIA_API_KEY, "
            "GEMINI_API_KEY ya OPENROUTER_API_KEY me se ek chahiye."
        )
    if provider == "nvidia":
        return NvidiaProvider(config.nvidia_api_key, config.nvidia_model, timeout=config.model_timeout)
    if provider == "gemini":
        return GeminiProvider(config.gemini_api_key, config.gemini_model, timeout=config.model_timeout)
    if provider == "openrouter":
        return OpenRouterProvider(
            config.openrouter_api_key, config.openrouter_model, timeout=config.model_timeout
        )
    if provider == "mock":
        return MockProvider()
    raise ModelError(f"Unknown MODEL_PROVIDER: {provider!r} (gemini, openrouter, mock me se chuno)")

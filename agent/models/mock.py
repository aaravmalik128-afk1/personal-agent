"""Mock provider: bina network, bina API key.

Do kaam ke liye:
  1. tests (scripted replies)
  2. `MODEL_PROVIDER=mock` - bot ka poora flow offline dekhne ke liye
"""

from __future__ import annotations

from typing import Any, Sequence

from .base import Message, ModelReply

OFFLINE_NOTE = (
    "(mock mode) Main offline mock provider pe hoon. .env me MODEL_PROVIDER=gemini "
    "ya openrouter karke apni free key daalo, phir main asli model se baat karunga."
)


class MockProvider:
    name = "mock"

    def __init__(self, script: Sequence[ModelReply] | None = None, default_text: str = OFFLINE_NOTE):
        self.script: list[ModelReply] = list(script or [])
        self.default_text = default_text
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> ModelReply:
        self.calls.append({"system": system, "messages": list(messages), "tools": list(tools)})
        if self.script:
            return self.script.pop(0)
        return ModelReply(text=self.default_text)

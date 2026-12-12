"""NVIDIA NIM provider - hosted, OpenAI-compatible.

Docs (yahi se liya, guess nahi):
  https://docs.api.nvidia.com/nim/reference/llm-apis
  https://build.nvidia.com/llms.txt

  Base URL:  https://integrate.api.nvidia.com/v1
  Endpoint:  POST /v1/chat/completions
  Auth:      Authorization: Bearer $NVIDIA_API_KEY

Payload/parse OpenAI wale hi hain, isliye `openrouter.py` ke functions reuse
hote hain - bas endpoint, header aur error ka naam alag hai.

Default model `nvidia/nemotron-3.5-bolt-e4b` isliye ki uske reference page pe
`tools`, `tool_choice` aur `tool_calls` documented hain (agent ko tool calling
chahiye). Doosra model chahiye to NVIDIA_MODEL variable badal do.
"""

from __future__ import annotations

from typing import Any, Sequence

from .base import Message, ModelError, ModelReply
from .openrouter import build_payload, parse_response
from .transport import post_json

ENDPOINT = "https://integrate.api.nvidia.com/v1/chat/completions"
DEFAULT_MODEL = "nvidia/nemotron-3.5-bolt-e4b"


class NvidiaProvider:
    name = "nvidia"

    def __init__(self, api_key: str, model: str = DEFAULT_MODEL, timeout: float = 60):
        if not api_key:
            raise ModelError(
                "NVIDIA_API_KEY set nahi hai. build.nvidia.com/settings se key lo "
                "(free) aur GitHub secret NVIDIA_API_KEY me daalo."
            )
        self.api_key = api_key
        self.model = (model or "").strip() or DEFAULT_MODEL
        self.timeout = timeout

    def complete(
        self,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> ModelReply:
        payload = build_payload(self.model, system, messages, tools)
        data = post_json(
            ENDPOINT,
            payload,
            headers={"Authorization": f"Bearer {self.api_key}"},
            timeout=self.timeout,
        )
        return parse_response(data, vendor="NVIDIA")

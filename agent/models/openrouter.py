"""OpenRouter provider (free models: id ke end me `:free`).

API OpenAI-compatible hai: POST /chat/completions.
"""

from __future__ import annotations

import json
from typing import Any, Sequence

from .base import Message, ModelError, ModelReply, ToolCall, new_call_id
from .transport import post_json

ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"


def to_openai_messages(system: str, messages: Sequence[Message]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if system:
        out.append({"role": "system", "content": system})
    for msg in messages:
        if msg.role == "user":
            out.append({"role": "user", "content": msg.text})
        elif msg.role == "assistant":
            entry: dict[str, Any] = {"role": "assistant", "content": msg.text or None}
            if msg.tool_calls:
                entry["tool_calls"] = [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {
                            "name": call.name,
                            "arguments": json.dumps(call.arguments or {}, ensure_ascii=False),
                        },
                    }
                    for call in msg.tool_calls
                ]
            if entry["content"] is None and "tool_calls" not in entry:
                entry["content"] = ""
            out.append(entry)
        elif msg.role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": msg.tool_call_id or "call_unknown",
                    "name": msg.tool_name or "tool",
                    "content": msg.text or "",
                }
            )
    return out


def build_payload(
    model: str,
    system: str,
    messages: Sequence[Message],
    tools: Sequence[dict[str, Any]],
    temperature: float = 0.4,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": to_openai_messages(system, messages),
        "temperature": temperature,
    }
    if tools:
        payload["tools"] = [{"type": "function", "function": dict(tool)} for tool in tools]
    return payload


def parse_response(data: dict[str, Any], vendor: str = "OpenRouter") -> ModelReply:
    """OpenAI-compatible jawab -> ModelReply. `vendor` sirf error message ke liye."""
    if "error" in data:
        error = data.get("error") or {}
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise ModelError(f"{vendor} error: {message or error}")
    choices = data.get("choices") or []
    if not choices:
        raise ModelError(f"{vendor} ne koi choice nahi bheji")
    message = choices[0].get("message") or {}
    text = message.get("content") or ""
    if isinstance(text, list):  # kuch models parts ki list bhejte hain
        text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
    calls: list[ToolCall] = []
    for raw in message.get("tool_calls") or []:
        function = raw.get("function") or {}
        arguments: dict[str, Any] = {}
        raw_args = function.get("arguments")
        if isinstance(raw_args, dict):
            arguments = raw_args
        elif isinstance(raw_args, str) and raw_args.strip():
            try:
                parsed = json.loads(raw_args)
                if isinstance(parsed, dict):
                    arguments = parsed
            except json.JSONDecodeError:
                arguments = {"_raw": raw_args}
        calls.append(
            ToolCall(
                id=raw.get("id") or new_call_id("o"),
                name=function.get("name") or "",
                arguments=arguments,
            )
        )
    return ModelReply(text=str(text).strip(), tool_calls=calls)


class OpenRouterProvider:
    name = "openrouter"

    def __init__(self, api_key: str, model: str, timeout: float = 60):
        if not api_key:
            raise ModelError(
                "OPENROUTER_API_KEY set nahi hai. openrouter.ai se free key lo aur .env me daalo."
            )
        if not model:
            raise ModelError(
                "OPENROUTER_MODEL khaali hai. openrouter.ai/models se koi ':free' model id daalo."
            )
        self.api_key = api_key
        self.model = model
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
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "X-Title": "personal-agent",
            },
            timeout=self.timeout,
        )
        return parse_response(data)

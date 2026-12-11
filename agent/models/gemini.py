"""Google Gemini provider (free tier, koi card nahi).

API: https://generativelanguage.googleapis.com/v1beta/models/<model>:generateContent
Payload/parse functions alag rakhe hain taaki test network ke bina chalein.
"""

from __future__ import annotations

import urllib.parse
from typing import Any, Sequence

from .base import Message, ModelError, ModelReply, ToolCall, new_call_id
from .transport import post_json

# Docs: POST https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def build_url(model: str, api_key: str) -> str:
    """Key query param me jaata hai (Google docs ka documented form)."""
    return ENDPOINT.format(model=model) + "?key=" + urllib.parse.quote(api_key, safe="")


def to_contents(messages: Sequence[Message]) -> list[dict[str, Any]]:
    """Neutral messages -> Gemini `contents`."""
    contents: list[dict[str, Any]] = []
    for msg in messages:
        if msg.role == "user":
            contents.append({"role": "user", "parts": [{"text": msg.text or " "}]})
        elif msg.role == "assistant":
            parts: list[dict[str, Any]] = []
            if msg.text:
                parts.append({"text": msg.text})
            for call in msg.tool_calls:
                parts.append(
                    {"functionCall": {"name": call.name, "args": call.arguments or {}}}
                )
            if not parts:
                parts.append({"text": " "})
            contents.append({"role": "model", "parts": parts})
        elif msg.role == "tool":
            contents.append(
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": msg.tool_name or "tool",
                                "response": {"result": msg.text or ""},
                            }
                        }
                    ],
                }
            )
    return contents


def build_payload(
    system: str,
    messages: Sequence[Message],
    tools: Sequence[dict[str, Any]],
    temperature: float = 0.4,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "contents": to_contents(messages),
        "generationConfig": {"temperature": temperature},
    }
    if system:
        payload["systemInstruction"] = {"parts": [{"text": system}]}
    if tools:
        payload["tools"] = [{"functionDeclarations": list(tools)}]
    return payload


def parse_response(data: dict[str, Any]) -> ModelReply:
    candidates = data.get("candidates") or []
    if not candidates:
        feedback = data.get("promptFeedback") or {}
        reason = feedback.get("blockReason") or "no candidates"
        raise ModelError(f"Gemini ne kuch nahi bheja ({reason})")
    content = candidates[0].get("content") or {}
    parts = content.get("parts") or []
    texts: list[str] = []
    calls: list[ToolCall] = []
    for part in parts:
        text = part.get("text")
        if text:
            texts.append(text)
        function_call = part.get("functionCall")
        if function_call:
            calls.append(
                ToolCall(
                    id=new_call_id("g"),
                    name=function_call.get("name") or "",
                    arguments=dict(function_call.get("args") or {}),
                )
            )
    return ModelReply(text="".join(texts).strip(), tool_calls=calls)


class GeminiProvider:
    name = "gemini"

    def __init__(self, api_key: str, model: str = "gemini-3.8-flash", timeout: float = 60):
        if not api_key:
            raise ModelError(
                "GEMINI_API_KEY set nahi hai. aistudio.google.com se free key lo "
                "aur .env me GEMINI_API_KEY=... daalo."
            )
        if not model:
            raise ModelError("GEMINI_MODEL khaali hai")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    def generate_with_media(self, mime_type: str, data: bytes, prompt: str) -> str:
        """Photo/voice note -> text. Gemini inline data leta hai (free tier)."""
        import base64

        url = build_url(self.model, self.api_key)
        payload = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "inline_data": {
                                "mime_type": mime_type,
                                "data": base64.b64encode(data).decode("ascii"),
                            }
                        },
                        {"text": prompt},
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.2},
        }
        response = post_json(url, payload, timeout=self.timeout)
        if "error" in response:
            error = response["error"] or {}
            raise ModelError(f"Gemini error: {error.get('message') or error}")
        return parse_response(response).text

    def complete(
        self,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> ModelReply:
        url = build_url(self.model, self.api_key)
        payload = build_payload(system, messages, tools)
        data = post_json(url, payload, timeout=self.timeout)
        if "error" in data:
            error = data["error"] or {}
            raise ModelError(f"Gemini error: {error.get('message') or error}")
        return parse_response(data)

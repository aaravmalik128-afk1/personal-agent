"""Model layer ka common shape.

Ek hi neutral message format, jise har provider apne API format me badalta
hai. Tool schema bhi neutral hai aur Gemini ke style me likha gaya hai
(lowercase JSON-schema types: "object", "string", ...) kyunki Gemini use
seedha leta hai; OpenRouter wale usko `{"type":"function","function":{...}}`
me wrap kar dete hain.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, Sequence, runtime_checkable


class ModelError(RuntimeError):
    """Model call fail hui: key missing, network down, ya API ne error diya."""


def new_call_id(prefix: str = "call") -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


@dataclass(frozen=True)
class ToolCall:
    """Model ne ek tool chalane ko kaha."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class Message:
    """Ek conversation message. role: user | assistant | tool."""

    role: str
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_call_id: str | None = None
    tool_name: str | None = None
    ts: str = ""

    @classmethod
    def user(cls, text: str) -> "Message":
        return cls(role="user", text=text, ts=now_iso())

    @classmethod
    def assistant(cls, text: str = "", tool_calls: Sequence[ToolCall] | None = None) -> "Message":
        return cls(role="assistant", text=text, tool_calls=list(tool_calls or []), ts=now_iso())

    @classmethod
    def tool_result(cls, call: ToolCall, content: str) -> "Message":
        return cls(
            role="tool", text=content, tool_call_id=call.id, tool_name=call.name, ts=now_iso()
        )


@dataclass
class ModelReply:
    """Model ka jawab: ya text, ya tool calls, ya dono."""

    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


@runtime_checkable
class Provider(Protocol):
    name: str

    def complete(
        self,
        system: str,
        messages: Sequence[Message],
        tools: Sequence[dict[str, Any]],
    ) -> ModelReply:
        ...

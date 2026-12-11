"""Tool registry: spec + handler + side-effect policy.

Side effects ka policy (ye hi safety ka core hai):

  read         - sirf padhna (file read, memory search, web page)
  local_write  - apne workspace me likhna (file write, memory append)
  network      - internet se kuch maangna (web fetch, browser)
  outbound     - kisi teesre bande ko kuch bhejna  -> HAMESHA confirm
  money        - paisa/credit kharch karna          -> HAMESHA confirm

`outbound` aur `money` tools ko model bypass nahi kar sakta: dispatch se pehle
runtime khud user se poochta hai, aur tool tabhi chalta hai jab user "haan"
bole. Iske alawa EXTRA_CONFIRM_TOOLS se kisi bhi tool ko confirm-list me daal
sakte ho.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

SIDE_EFFECT_READ = "read"
SIDE_EFFECT_LOCAL_WRITE = "local_write"
SIDE_EFFECT_NETWORK = "network"
SIDE_EFFECT_OUTBOUND = "outbound"
SIDE_EFFECT_MONEY = "money"

SIDE_EFFECTS = (
    SIDE_EFFECT_READ,
    SIDE_EFFECT_LOCAL_WRITE,
    SIDE_EFFECT_NETWORK,
    SIDE_EFFECT_OUTBOUND,
    SIDE_EFFECT_MONEY,
)

# Ye kabhi bhi bina user ki permission ke nahi chalenge.
ALWAYS_CONFIRM = frozenset({SIDE_EFFECT_OUTBOUND, SIDE_EFFECT_MONEY})

JSON_TYPES = {"string", "number", "integer", "boolean", "array", "object"}


class ToolError(RuntimeError):
    """Tool ke andar ki samajh me aane wali galti."""


@dataclass
class ToolResult:
    ok: bool
    content: str = ""
    error: str | None = None

    @classmethod
    def success(cls, content: str) -> "ToolResult":
        return cls(ok=True, content=content)

    @classmethod
    def failure(cls, error: str) -> "ToolResult":
        return cls(ok=False, content="", error=error)

    def as_tool_text(self) -> str:
        """Model ko wapas dene ke liye text."""
        if self.ok:
            return self.content
        return f"ERROR: {self.error}"


Handler = Callable[[dict[str, Any]], ToolResult]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    handler: Handler
    side_effects: str = SIDE_EFFECT_READ
    confirm_hint: str = ""

    def __post_init__(self) -> None:
        if not self.name or not self.name.replace("_", "").isalnum():
            raise ToolError(f"tool name galat hai: {self.name!r}")
        if self.side_effects not in SIDE_EFFECTS:
            raise ToolError(f"{self.name}: side_effects {self.side_effects!r} galat hai")
        if self.parameters.get("type") != "object":
            raise ToolError(f"{self.name}: parameters ka type 'object' hona chahiye")
        for prop_name, prop in (self.parameters.get("properties") or {}).items():
            prop_type = prop.get("type")
            if prop_type not in JSON_TYPES:
                raise ToolError(f"{self.name}.{prop_name}: type {prop_type!r} galat hai")

    def spec(self) -> dict[str, Any]:
        """Provider-neutral JSON schema (Gemini style)."""
        return {
            "name": self.name,
            "description": self.description,
            "parameters": self.parameters,
        }

    def validate_args(self, arguments: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(arguments, Mapping):
            raise ToolError("arguments ek object hona chahiye")
        properties = self.parameters.get("properties") or {}
        required = self.parameters.get("required") or []
        clean: dict[str, Any] = {}
        for key in required:
            if key not in arguments or arguments[key] in (None, ""):
                raise ToolError(f"'{key}' chahiye")
        for key, value in arguments.items():
            if key not in properties:
                continue  # extra args ignore, model galti karta hai
            expected = properties[key].get("type")
            if value is None:
                continue
            if expected == "string" and not isinstance(value, str):
                raise ToolError(f"'{key}' string hona chahiye")
            if expected == "integer" and not isinstance(value, int):
                if isinstance(value, float) and value.is_integer():
                    value = int(value)
                elif isinstance(value, str) and value.strip().lstrip("-").isdigit():
                    value = int(value.strip())
                else:
                    raise ToolError(f"'{key}' integer hona chahiye")
            if expected == "number" and isinstance(value, bool):
                raise ToolError(f"'{key}' number hona chahiye")
            if expected == "boolean" and not isinstance(value, bool):
                raise ToolError(f"'{key}' true/false hona chahiye")
            if expected == "array" and not isinstance(value, list):
                raise ToolError(f"'{key}' list hona chahiye")
            clean[key] = value
        return clean

    def call(self, arguments: Mapping[str, Any]) -> ToolResult:
        try:
            clean = self.validate_args(arguments)
        except ToolError as exc:
            return ToolResult.failure(f"{self.name}: {exc}")
        try:
            result = self.handler(clean)
        except ToolError as exc:
            return ToolResult.failure(f"{self.name}: {exc}")
        except Exception as exc:  # noqa: BLE001 - tool crash se bot na mare
            return ToolResult.failure(f"{self.name} crash hua: {type(exc).__name__}: {exc}")
        if not isinstance(result, ToolResult):
            return ToolResult.failure(f"{self.name} ne galat result diya")
        return result


@dataclass
class ToolRegistry:
    tools: dict[str, Tool] = field(default_factory=dict)
    extra_confirm: set[str] = field(default_factory=set)
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("agent.tools"))
    # Runtime har tool call se pehle set karta hai - task jaise tools ko pata
    # chale ki kaun sa chat kaam kar raha hai.
    current_chat_id: int = 0

    @classmethod
    def from_tools(
        cls,
        tools: Sequence[Tool],
        extra_confirm: Sequence[str] = (),
        logger: logging.Logger | None = None,
    ) -> "ToolRegistry":
        registry: dict[str, Tool] = {}
        for tool in tools:
            if tool.name in registry:
                raise ToolError(f"duplicate tool: {tool.name}")
            registry[tool.name] = tool
        return cls(
            tools=registry,
            extra_confirm=set(extra_confirm or ()),
            logger=logger or logging.getLogger("agent.tools"),
        )

    # ------------------------------------------------------------------ query
    def specs(self) -> list[dict[str, Any]]:
        return [tool.spec() for tool in self.tools.values()]

    def names(self) -> list[str]:
        return sorted(self.tools)

    def get(self, name: str) -> Tool | None:
        return self.tools.get(name)

    def requires_confirmation(self, name: str) -> bool:
        tool = self.tools.get(name)
        if tool is None:
            return False
        if tool.side_effects in ALWAYS_CONFIRM:
            return True
        return name in self.extra_confirm

    def describe(self, name: str) -> str:
        tool = self.tools.get(name)
        if tool is None:
            return name
        return f"{tool.name} ({tool.side_effects})"

    # --------------------------------------------------------------- dispatch
    def dispatch(self, name: str, arguments: Mapping[str, Any] | None = None) -> ToolResult:
        tool = self.tools.get(name)
        if tool is None:
            return ToolResult.failure(
                f"aisa koi tool nahi hai: {name!r}. Available: {', '.join(self.names())}"
            )
        return tool.call(arguments or {})

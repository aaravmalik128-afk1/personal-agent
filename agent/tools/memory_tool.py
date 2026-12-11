"""Memory tools: agent apni memory me likh sakta hai aur usme dhoondh sakta hai."""

from __future__ import annotations

from ..memory import MemoryStore
from .base import SIDE_EFFECT_LOCAL_WRITE, SIDE_EFFECT_READ, Tool, ToolResult


def build_memory_tools(store: MemoryStore) -> list[Tool]:
    def memory_append(args: dict) -> ToolResult:
        text = args.get("text", "")
        if not text or not text.strip():
            return ToolResult.failure("memory_append: text khaali hai")
        tags_raw = args.get("tags") or ""
        tags = [t.strip() for t in str(tags_raw).split(",") if t.strip()]
        entry = store.append(text, tags=tags)
        return ToolResult.success(f"memory me save ho gaya ({entry.ts})")

    def memory_search(args: dict) -> ToolResult:
        query = args.get("query", "")
        limit = int(args.get("limit") or 5)
        limit = max(1, min(limit, 20))
        hits = store.search(query, limit=limit)
        if not hits:
            return ToolResult.success(f"'{query}' ke liye memory me kuch nahi mila.")
        lines = [f"'{query}' ke {len(hits)} result:"]
        for entry in hits:
            tag_part = f" [{', '.join(entry.tags)}]" if entry.tags else ""
            body = entry.text.replace("\n", " ")
            if len(body) > 500:
                body = body[:500] + "..."
            lines.append(f"- ({entry.ts}){tag_part} {body}")
        return ToolResult.success("\n".join(lines))

    def memory_recent(args: dict) -> ToolResult:
        limit = int(args.get("limit") or 10)
        limit = max(1, min(limit, 50))
        entries = store.recent(limit)
        if not entries:
            return ToolResult.success("memory khaali hai.")
        return ToolResult.success(
            "\n".join(f"- ({e.ts}) {e.text.replace(chr(10), ' ')[:300]}" for e in entries)
        )

    return [
        Tool(
            name="memory_append",
            description=(
                "Permanent memory me ek baat likho jo aage yaad rakhni hai "
                "(user ki pasand, project ka status, decision)."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "text": {"type": "string", "description": "kya yaad rakhna hai"},
                    "tags": {"type": "string", "description": "comma se alag tags, optional"},
                },
                "required": ["text"],
            },
            handler=memory_append,
            side_effects=SIDE_EFFECT_LOCAL_WRITE,
        ),
        Tool(
            name="memory_search",
            description="Purani memory me keyword se dhoondho.",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "kya dhoondhna hai"},
                    "limit": {"type": "integer", "description": "default 5"},
                },
                "required": ["query"],
            },
            handler=memory_search,
            side_effects=SIDE_EFFECT_READ,
        ),
        Tool(
            name="memory_recent",
            description="Memory ki sabse nayi entries dekho.",
            parameters={
                "type": "object",
                "properties": {"limit": {"type": "integer", "description": "default 10"}},
                "required": [],
            },
            handler=memory_recent,
            side_effects=SIDE_EFFECT_READ,
        ),
    ]

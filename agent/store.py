"""v2 state: conversations aur memory Supabase me.

Runtime ko farak nahi padta - usko `Message` list aur ek memory object chahiye.
Yahan wahi interface diya gaya hai jo v1 ke file store ne diya tha, taaki turn
logic dobara na likhna pade.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Sequence

from .memory import MemoryEntry, rank_entries
from .models.base import Message, ToolCall
from .recall import Document
from .supabase import SupabaseClient

CONVERSATIONS_TABLE = "conversations"
MEMORY_TABLE = "memory_entries"
INBOX_TABLE = "inbox"
BOT_STATE_TABLE = "bot_state"

MAX_HISTORY_MESSAGES = 80   # DB me per chat (runtime apna chhota limit khud rakhta hai)
MAX_MEMORY_FETCH = 500      # search ke liye itni latest entries padhte hain


# --------------------------------------------------------------- serializing
def message_to_dict(message: Message) -> dict[str, Any]:
    return {
        "role": message.role,
        "text": message.text,
        "tool_calls": [
            {"id": call.id, "name": call.name, "arguments": dict(call.arguments or {})}
            for call in message.tool_calls
        ],
        "tool_call_id": message.tool_call_id,
        "tool_name": message.tool_name,
        "ts": message.ts or None,
    }


def dict_to_message(raw: dict[str, Any]) -> Message:
    calls = [
        ToolCall(
            id=str(item.get("id") or "call_unknown"),
            name=str(item.get("name") or ""),
            arguments=dict(item.get("arguments") or {}),
        )
        for item in (raw.get("tool_calls") or [])
        if isinstance(item, dict)
    ]
    return Message(
        role=str(raw.get("role") or "user"),
        text=str(raw.get("text") or ""),
        tool_calls=calls,
        tool_call_id=raw.get("tool_call_id"),
        tool_name=raw.get("tool_name"),
        ts=str(raw.get("ts") or ""),
    )


@dataclass
class ConversationState:
    messages: list[Message] = field(default_factory=list)
    pending: dict[str, Any] | None = None
    last_update_id: int = 0


# ------------------------------------------------------------ conversations
class ConversationStore:
    def __init__(self, client: SupabaseClient, table: str = CONVERSATIONS_TABLE):
        self.client = client
        self.table = table

    def load(self, chat_id: int) -> ConversationState:
        rows = self.client.select(
            self.table, {"chat_id": f"eq.{int(chat_id)}", "select": "*", "limit": "1"}
        )
        if not rows:
            return ConversationState()
        row = rows[0]
        raw_messages = row.get("messages") or []
        messages = [dict_to_message(m) for m in raw_messages if isinstance(m, dict)]
        return ConversationState(
            messages=messages,
            pending=row.get("pending"),
            last_update_id=int(row.get("last_update_id") or 0),
        )

    def save(
        self,
        chat_id: int,
        messages: Sequence[Message],
        pending: dict[str, Any] | None,
        last_update_id: int,
    ) -> None:
        trimmed = list(messages)[-MAX_HISTORY_MESSAGES:]
        row = {
            "chat_id": int(chat_id),
            "messages": [message_to_dict(m) for m in trimmed],
            "pending": pending,
            "last_update_id": int(last_update_id),
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        self.client.insert(self.table, row, on_conflict="chat_id")


    def documents(self, limit_chats: int = 20) -> list[Document]:
        """Purani baatein recall ke liye (tool messages chhod ke)."""
        rows = self.client.select(
            self.table,
            {"select": "chat_id,messages,updated_at", "order": "updated_at.desc", "limit": str(limit_chats)},
        )
        documents: list[Document] = []
        for row in reversed(rows):  # purana pehle, taaki ordering stable rahe
            fallback_ts = str(row.get("updated_at") or "")
            for raw in row.get("messages") or []:
                if not isinstance(raw, dict):
                    continue
                message = dict_to_message(raw)
                if message.role == "tool" or not (message.text or "").strip():
                    continue
                documents.append(
                    Document(
                        kind="chat",
                        text=message.text,
                        ts=message.ts or fallback_ts,
                        role=message.role,
                    )
                )
        return documents


# -------------------------------------------------------------------- memory
class SupabaseMemory:
    """`MemoryStore` jaisa hi interface, par rows DB me.

    Search ke liye latest `fetch_limit` entries padh ke wahi keyword scoring
    chalti hai jo v1 me thi (`rank_entries`). Bade scale ke liye Postgres
    full-text search better hoga - v2 me zarurat nahi.
    """

    def __init__(
        self,
        client: SupabaseClient,
        chat_id: int | None = None,
        table: str = MEMORY_TABLE,
        fetch_limit: int = MAX_MEMORY_FETCH,
    ):
        self.client = client
        self.chat_id = chat_id
        self.table = table
        self.fetch_limit = fetch_limit

    def append(self, text: str, tags: list[str] | None = None) -> MemoryEntry:
        body = (text or "").strip()
        if not body:
            raise ValueError("memory me khaali text nahi daal sakte")
        row = {
            "text": body[:8000],
            "tags": [t.strip() for t in (tags or []) if t and t.strip()],
        }
        if self.chat_id is not None:
            row["chat_id"] = int(self.chat_id)
        self.client.insert(self.table, row)
        return MemoryEntry(ts=datetime.now().astimezone().isoformat(timespec="seconds"), text=body)

    def entries(self) -> list[MemoryEntry]:
        rows = self.client.select(
            self.table,
            {
                "select": "id,text,tags,created_at",
                "order": "created_at.desc",
                "limit": str(self.fetch_limit),
            },
        )
        rows = list(reversed(rows))  # purana pehle, taaki tie-break naya jeete
        entries: list[MemoryEntry] = []
        for index, row in enumerate(rows):
            entries.append(
                MemoryEntry(
                    ts=str(row.get("created_at") or ""),
                    text=str(row.get("text") or ""),
                    tags=list(row.get("tags") or []),
                    index=index,
                )
            )
        return [e for e in entries if e.text]

    def recent(self, limit: int = 5) -> list[MemoryEntry]:
        if limit <= 0:
            return []
        return self.entries()[-limit:]

    def search(self, query: str, limit: int = 5) -> list[MemoryEntry]:
        return rank_entries(self.entries(), query, limit)

    def render_recent(self, limit: int = 5, max_chars: int = 1200) -> str:
        lines = []
        for entry in self.recent(limit):
            text = entry.text.replace("\n", " ").strip()
            if len(text) > 300:
                text = text[:300] + "..."
            lines.append(f"- ({entry.ts[:10]}) {text}")
        return "\n".join(lines)[:max_chars]

    def stats(self) -> dict[str, int]:
        entries = self.entries()
        return {"entries": len(entries), "chars": sum(len(e.text) for e in entries)}


# ------------------------------------------------------------------ bot state
class BotState:
    """Chhoti key-value table (jaise Telegram ka getUpdates offset)."""

    def __init__(self, client: SupabaseClient, table: str = BOT_STATE_TABLE):
        self.client = client
        self.table = table

    def get(self, key: str, default: Any = None) -> Any:
        rows = self.client.select(self.table, {"key": f"eq.{key}", "select": "value", "limit": "1"})
        if not rows:
            return default
        value = rows[0].get("value")
        return default if value is None else value

    def set(self, key: str, value: Any) -> None:
        self.client.insert(
            self.table,
            {
                "key": key,
                "value": value,
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
            on_conflict="key",
        )

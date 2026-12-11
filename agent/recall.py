"""Recall: memory notes aur purani baatein, ek hi ranking se.

Do jagah se cheezein aati hain:

  notes  - `memory_entries` (jo agent ne khud yaad rakhne ko likha)
  chats  - purane conversations (user ke messages aur agent ke jawab)

Ranking simple aur samajh me aane wali hai: keyword coverage, source ka weight,
aur thodi recency. Koi embedding nahi - free tier pe chalta rehna chahiye.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Iterable, Sequence

WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)

MEMORY_WEIGHT = 1.3
ROLE_WEIGHTS = {"user": 1.1, "assistant": 0.9}
RECENT_DAYS = 7
MONTH_DAYS = 30
MAX_DOCUMENTS = 800
SNIPPET_CHARS = 300


def tokenise(text: str) -> list[str]:
    return [t.lower() for t in WORD_RE.findall(text or "") if len(t) > 1]


@dataclass(frozen=True)
class Document:
    """Ek searchable tukda: ya note, ya ek chat message."""

    kind: str          # "note" | "chat"
    text: str
    ts: str = ""
    role: str = ""     # chat ke liye: user | assistant

    @property
    def label(self) -> str:
        when = (self.ts or "")[:10]
        if self.kind == "note":
            return f"note {when}".strip()
        who = "user" if self.role != "assistant" else "agent"
        return f"{who} {when}".strip()


@dataclass
class Hit:
    document: Document
    score: float
    matched: int = 0
    total: int = 0
    extra: dict = field(default_factory=dict)


def _age_days(ts: str, now: datetime) -> float | None:
    if not ts:
        return None
    text = ts.replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return max(0.0, (now - moment).total_seconds() / 86400.0)


def _recency_bonus(age: float | None) -> float:
    if age is None:
        return 0.0
    if age <= RECENT_DAYS:
        return 1.5
    if age <= MONTH_DAYS:
        return 0.7
    return 0.0


def rank_documents(
    documents: Iterable[Document],
    query: str,
    limit: int = 5,
    now: datetime | None = None,
) -> list[Hit]:
    """Keyword ranking. Aadhe se zyada words mile to hi hit."""
    wanted = tokenise(query)
    if not wanted or limit <= 0:
        return []
    moment = now or datetime.now(timezone.utc)
    needed = 1 if len(wanted) <= 2 else math.ceil(len(wanted) / 2)

    hits: list[Hit] = []
    for document in documents:
        haystack = (document.text or "").lower()
        if not haystack:
            continue
        matched = 0
        strength = 0.0
        for word in wanted:
            count = haystack.count(word)
            if count:
                matched += 1
                strength += 1.0 + min(count, 3) * 0.5
        if matched < needed:
            continue
        weight = MEMORY_WEIGHT if document.kind == "note" else ROLE_WEIGHTS.get(document.role, 1.0)
        score = (strength + matched * 2.0) * weight + _recency_bonus(_age_days(document.ts, moment))
        hits.append(Hit(document=document, score=score, matched=matched, total=len(wanted)))

    hits.sort(key=lambda h: (h.score, h.document.ts or ""), reverse=True)
    return hits[:limit]


def format_hits(hits: Sequence[Hit], query: str) -> str:
    """Model ko dene ke liye compact text."""
    if not hits:
        return f"'{query}' ke liye notes aur purani baaton me kuch nahi mila."
    lines = [f"'{query}' ke {len(hits)} result (naya pehle nahi, score ke hisaab se):"]
    for hit in hits:
        body = " ".join((hit.document.text or "").split())
        if len(body) > SNIPPET_CHARS:
            body = body[:SNIPPET_CHARS] + "..."
        lines.append(f"- [{hit.document.label}] {body}")
    return "\n".join(lines)


class Recaller:
    """Notes + chats ko ek jagah se search karta hai.

    Dono providers callables hain, taaki store ko koi farak na pade - v1 file
    memory ho ya v2 Supabase.
    """

    def __init__(
        self,
        notes_provider: Callable[[], Iterable[Document]],
        chats_provider: Callable[[], Iterable[Document]] | None = None,
        max_documents: int = MAX_DOCUMENTS,
    ):
        self.notes_provider = notes_provider
        self.chats_provider = chats_provider
        self.max_documents = max_documents

    def documents(self, scope: str = "all") -> list[Document]:
        docs: list[Document] = []
        if scope in {"all", "notes"}:
            docs.extend(self.notes_provider())
        if scope in {"all", "chats"} and self.chats_provider is not None:
            docs.extend(self.chats_provider())
        return docs[-self.max_documents:]

    def search(self, query: str, limit: int = 5, scope: str = "all") -> list[Hit]:
        return rank_documents(self.documents(scope), query, limit=limit)

    @property
    def has_chats(self) -> bool:
        return self.chats_provider is not None

"""Persistent memory: ek plain-text markdown file, append-only.

Format (per entry):

    ## 2026-12-11T18:30:00+05:30 [tag1, tag2]
    text yahan...

Koi database nahi - file ko `cat` karke padh sakte ho, backup me copy kar
sakte ho, git me daal sakte ho. Search simple keyword scoring se hoti hai
(AND of words, score = kitni baar mila + recency tie-break).
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

HEADER_RE = re.compile(r"^##\s+(?P<ts>\S+)(?:\s+\[(?P<tags>[^\]]*)\])?\s*$")
WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
DEFAULT_TITLE = "# Memory\n\n"
MAX_ENTRY_CHARS = 8000


@dataclass
class MemoryEntry:
    ts: str
    text: str
    tags: list[str] = field(default_factory=list)
    index: int = 0

    def render(self) -> str:
        tag_part = f" [{', '.join(self.tags)}]" if self.tags else ""
        return f"## {self.ts}{tag_part}\n{self.text.strip()}\n"


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _tokens(text: str) -> list[str]:
    return [t.lower() for t in WORD_RE.findall(text or "") if len(t) > 1]


def rank_entries(entries: list[MemoryEntry], query: str, limit: int = 5) -> list[MemoryEntry]:
    """Keyword scoring: jitne zyada words mile utna achha, phir count.

    Pure function - file store aur Supabase store dono isi ko use karte hain.
    Tie-break `entry.index` se hota hai (bada index = naya entry jeetta hai),
    isliye entries purane-se-naye order me honi chahiye.
    """
    wanted = _tokens(query)
    if not wanted or limit <= 0:
        return []
    scored: list[tuple[float, int, MemoryEntry]] = []
    for entry in entries:
        haystack = f"{entry.text} {' '.join(entry.tags)}".lower()
        hits = 0
        missing = 0
        for word in wanted:
            count = haystack.count(word)
            if count:
                hits += count
            else:
                missing += 1
        if missing == len(wanted):
            continue
        score = (len(wanted) - missing) * 10 + hits
        if missing:
            score -= 5
        scored.append((float(score), entry.index, entry))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:limit]]


class MemoryStore:
    """Append + search ek hi file pe. Thread-safe (ek process ke andar)."""

    def __init__(self, path: str | Path, max_entries: int = 5000):
        self.path = Path(path)
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text(DEFAULT_TITLE, encoding="utf-8")

    # ------------------------------------------------------------------ write
    def append(self, text: str, tags: list[str] | None = None) -> MemoryEntry:
        body = (text or "").strip()
        if not body:
            raise ValueError("memory me khaali text nahi daal sakte")
        if len(body) > MAX_ENTRY_CHARS:
            body = body[:MAX_ENTRY_CHARS] + "\n...(kata hua)"
        clean_tags = [t.strip() for t in (tags or []) if t and t.strip()]
        entry = MemoryEntry(ts=_now(), text=body, tags=clean_tags)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                if fh.tell() > 0:
                    fh.write("\n")
                fh.write(entry.render())
            self._maybe_rotate()
        entry.index = len(self.entries())
        return entry

    def _maybe_rotate(self) -> None:
        """File bahut badi ho jaaye to purani half alag file me le jao."""
        try:
            if self.path.stat().st_size < 2_000_000:
                return
        except OSError:
            return
        entries = self._parse()
        if len(entries) <= 1:
            return
        keep = entries[len(entries) // 2 :]
        archive = self.path.with_name(f"{self.path.stem}-archive-{datetime.now():%Y%m%d%H%M%S}{self.path.suffix}")
        head = entries[: len(entries) // 2]
        archive.write_text(DEFAULT_TITLE + "\n".join(e.render() for e in head), encoding="utf-8")
        self.path.write_text(DEFAULT_TITLE + "\n".join(e.render() for e in keep), encoding="utf-8")

    # ------------------------------------------------------------------- read
    def _parse(self) -> list[MemoryEntry]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        entries: list[MemoryEntry] = []
        current_ts: str | None = None
        current_tags: list[str] = []
        buffer: list[str] = []
        for line in raw.splitlines():
            match = HEADER_RE.match(line.strip())
            if match:
                if current_ts is not None:
                    entries.append(
                        MemoryEntry(ts=current_ts, text="\n".join(buffer).strip(), tags=current_tags)
                    )
                current_ts = match.group("ts")
                tags_raw = match.group("tags") or ""
                current_tags = [t.strip() for t in tags_raw.split(",") if t.strip()]
                buffer = []
            elif current_ts is not None:
                buffer.append(line)
        if current_ts is not None:
            entries.append(MemoryEntry(ts=current_ts, text="\n".join(buffer).strip(), tags=current_tags))
        for i, entry in enumerate(entries):
            entry.index = i
        return [e for e in entries if e.text]

    def entries(self) -> list[MemoryEntry]:
        with self._lock:
            return self._parse()

    def recent(self, limit: int = 5) -> list[MemoryEntry]:
        if limit <= 0:
            return []
        return self.entries()[-limit:]

    def search(self, query: str, limit: int = 5) -> list[MemoryEntry]:
        """Keyword search (scoring `rank_entries` me hai)."""
        return rank_entries(self.entries(), query, limit)

    def stats(self) -> dict[str, int]:
        entries = self.entries()
        return {
            "entries": len(entries),
            "chars": sum(len(e.text) for e in entries),
        }

    def render_recent(self, limit: int = 5, max_chars: int = 1200) -> str:
        """System prompt me daalne ke liye chhota text."""
        entries = self.recent(limit)
        if not entries:
            return ""
        lines = []
        for entry in entries:
            text = entry.text.replace("\n", " ").strip()
            if len(text) > 300:
                text = text[:300] + "..."
            lines.append(f"- ({entry.ts[:10]}) {text}")
        out = "\n".join(lines)
        return out[:max_chars]

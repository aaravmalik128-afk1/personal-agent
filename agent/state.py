"""State store: ek JSON file, jo GitHub Actions runs ke beech bachi rehti hai.

Pehle design me state Supabase (Postgres) me thi. Uske liye ek aur account
chahiye tha. Yahan wahi cheez ek file me hai: poora state ek JSON document
(`{"tables": {...}, "seq": {...}}`), aur workflow usse repo ki `agent-state`
branch me ek commit ke roop me push karta hai (encrypted - dekho README).

`JsonStateClient` ka interface bilkul `SupabaseClient` jaisa hai (select /
insert / update / delete, wahi `eq.` filters aur `order`/`limit` params),
isliye `store.py` ke saare classes - ConversationStore, SupabaseMemory,
BotState, TaskStore - bina badle chalte hain.

Do backend hain, aur env decide karta hai:

    SUPABASE_URL + SUPABASE_SERVICE_KEY mile    -> Supabase (optional, purana)
    warna                                       -> STATE_FILE (default state/state.json)

Errors `SupabaseError` hote hain (same class), taaki call sites pe ek hi
`except` chale. Naam purana hai, matlab "state backend ne error diya".
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

from .supabase import SupabaseClient, SupabaseError

DEFAULT_STATE_FILE = "state/state.json"
MAX_MEMORY_ROWS = 2000      # state file bahut na bade; search latest 500 hi padhta hai

META_PARAMS = {"select", "order", "limit", "offset", "on_conflict"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _matches(row: Mapping[str, Any], filters: Mapping[str, str]) -> bool:
    """PostgREST ke `eq.` filters, bas wahi jo hum use karte hain."""
    for key, spec in filters.items():
        if key in META_PARAMS:
            continue
        if not isinstance(spec, str) or not spec.startswith("eq."):
            raise SupabaseError(f"state store sirf 'eq.' filter samajhta hai: {key}={spec}")
        expected = spec[3:]
        actual = row.get(key)
        if isinstance(actual, bool):
            if str(actual).lower() != expected.lower():
                return False
        elif str(actual) != expected and actual != expected:
            return False
    return True


def _apply_order(rows: list[dict[str, Any]], order: str | None) -> list[dict[str, Any]]:
    if not order:
        return rows
    field, _, direction = order.partition(".")
    reverse = direction.strip().lower() == "desc"
    return sorted(rows, key=lambda r: (r.get(field) is None, r.get(field)), reverse=reverse)


class JsonStateClient:
    """`SupabaseClient` jaisa interface, par data ek JSON file me.

    Har write turant disk pe jaata hai (atomic replace), isliye job beech me
    mare to bhi jo likha gaya wo bacha rehta hai. Workflow file ko run ke
    aakhir me branch pe push karta hai.
    """

    def __init__(self, path: str | os.PathLike[str], prune_memory: int = MAX_MEMORY_ROWS):
        self.path = Path(path)
        self.prune_memory = int(prune_memory)
        self.writes = 0
        self._data = self._load()

    # ------------------------------------------------------------- load/save
    def _load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {"tables": {}, "seq": {}}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            # Chup-chaap khaali state se shuru nahi karte: usse owner binding
            # dobara ho jaati hai (kisi aur ke haath me ja sakti hai).
            raise SupabaseError(
                f"state file {self.path} padhi nahi ja rahi (JSON kharab hai): {exc}"
            ) from None
        if not isinstance(raw, dict):
            raise SupabaseError(f"state file {self.path} me object hona chahiye")
        tables = raw.get("tables")
        seq = raw.get("seq")
        return {
            "tables": {str(k): [dict(r) for r in v if isinstance(r, dict)]
                       for k, v in (tables or {}).items() if isinstance(v, list)},
            "seq": {str(k): int(v) for k, v in (seq or {}).items() if isinstance(v, (int, str))},
        }

    def flush(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._data, ensure_ascii=False, sort_keys=True)
        handle, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".state-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        self.writes += 1

    # ---------------------------------------------------------------- tables
    def _rows(self, table: str) -> list[dict[str, Any]]:
        return self._data["tables"].setdefault(str(table), [])

    def _next_id(self, table: str) -> int:
        table = str(table)
        current = int(self._data["seq"].get(table) or 0)
        rows = self._rows(table)
        if rows:
            current = max(current, max(int(r.get("id") or 0) for r in rows))
        current += 1
        self._data["seq"][table] = current
        return current

    def _defaults(self, table: str, row: dict[str, Any]) -> None:
        if table == "memory_entries":
            row.setdefault("created_at", _now())
            row.setdefault("tags", [])
        elif table == "inbox":
            row.setdefault("processed", False)
            row.setdefault("created_at", _now())
        elif table == "tasks":
            row.setdefault("status", "pending")
            row.setdefault("cursor", 0)
            row.setdefault("results", [])
            row.setdefault("created_at", _now())
        elif table == "conversations":
            row.setdefault("updated_at", _now())

    def _prune(self, table: str) -> None:
        if table == "memory_entries" and self.prune_memory > 0:
            rows = self._rows(table)
            if len(rows) > self.prune_memory:
                keep = sorted(rows, key=lambda r: int(r.get("id") or 0))[-self.prune_memory :]
                self._data["tables"][table] = keep

    # --------------------------------------------------------------- queries
    def select(self, table: str, params: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        params = dict(params or {})
        rows = [dict(r) for r in self._rows(table) if _matches(r, params)]
        rows = _apply_order(rows, params.get("order"))
        if params.get("limit"):
            try:
                rows = rows[: int(params["limit"])]
            except (TypeError, ValueError):
                pass
        return rows

    def insert(
        self,
        table: str,
        rows: Iterable[Mapping[str, Any]] | Mapping[str, Any],
        on_conflict: str | None = None,
        ignore_duplicates: bool = False,
    ) -> list[dict[str, Any]]:
        table = str(table)
        payload = [dict(r) for r in (rows if isinstance(rows, (list, tuple)) else [rows])]
        bucket = self._rows(table)
        written: list[dict[str, Any]] = []
        for row in payload:
            row.setdefault("id", self._next_id(table))
            self._defaults(table, row)
            existing = None
            if on_conflict:
                existing = next(
                    (r for r in bucket if r.get(on_conflict) == row.get(on_conflict)), None
                )
            if existing is not None:
                if ignore_duplicates:
                    continue
                existing.update(row)
                written.append(dict(existing))
                continue
            bucket.append(row)
            written.append(dict(row))
        self._prune(table)
        self.flush()
        return written

    def update(
        self, table: str, params: Mapping[str, str], patch: Mapping[str, Any]
    ) -> list[dict[str, Any]]:
        params = dict(params or {})
        touched: list[dict[str, Any]] = []
        for row in self._rows(table):
            if _matches(row, params):
                row.update(dict(patch))
                touched.append(dict(row))
        if touched:
            self.flush()
        return touched

    def delete(self, table: str, params: Mapping[str, str]) -> None:
        params = dict(params or {})
        table = str(table)
        before = self._rows(table)
        kept = [row for row in before if not _matches(row, params)]
        if len(kept) != len(before):
            self._data["tables"][table] = kept
            self.flush()

    # ------------------------------------------------------------------ misc
    @property
    def backend(self) -> str:
        return f"file:{self.path}"


def open_state(env: Mapping[str, Any], timeout: float = 20.0) -> Any:
    """Env se state backend chuno: Supabase (agar keys hain) warna JSON file."""
    url = str(env.get("SUPABASE_URL") or "").strip()
    key = str(env.get("SUPABASE_SERVICE_KEY") or "").strip()
    if url and key:
        return SupabaseClient(url, key, timeout=timeout)
    path = str(env.get("STATE_FILE") or "").strip() or DEFAULT_STATE_FILE
    return JsonStateClient(Path(path))


def state_label(client: Any) -> str:
    """Logs ke liye: kaunsa backend chal raha hai (koi secret nahi)."""
    backend = getattr(client, "backend", None)
    if isinstance(backend, str):
        return backend
    url = getattr(client, "url", "")
    return f"supabase:{url}" if url else "supabase"

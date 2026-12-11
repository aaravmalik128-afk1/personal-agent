"""Test doubles: Supabase ka in-memory nakli, aur chhote helpers.

Koi socket nahi khulta - ye sirf dict/list pe kaam karta hai.
"""

from __future__ import annotations

import itertools
from typing import Any, Iterable, Mapping

META_PARAMS = {"select", "order", "limit", "offset", "on_conflict"}


def _matches(row: Mapping[str, Any], filters: Mapping[str, str]) -> bool:
    for key, spec in filters.items():
        if key in META_PARAMS:
            continue
        if not isinstance(spec, str) or not spec.startswith("eq."):
            raise AssertionError(f"FakeSupabase sirf eq. filter samajhta hai: {key}={spec}")
        expected = spec[3:]
        actual = row.get(key)
        if isinstance(actual, bool):
            if str(actual).lower() != expected.lower():
                return False
        elif str(actual) != expected and actual != expected:
            return False
    return True


def _apply_order(rows: list[dict], order: str | None) -> list[dict]:
    if not order:
        return rows
    field, _, direction = order.partition(".")
    reverse = direction.lower() == "desc"
    return sorted(rows, key=lambda r: (r.get(field) is None, r.get(field)), reverse=reverse)


class FakeSupabase:
    """`SupabaseClient` jaisa hi interface - bilkul wahi method naam."""

    def __init__(self) -> None:
        self.tables: dict[str, list[dict[str, Any]]] = {
            "conversations": [],
            "memory_entries": [],
            "inbox": [],
        }
        self.calls: list[tuple[str, str]] = []
        self._ids = itertools.count(1)
        self.fail_on: str | None = None  # method naam -> error

    # ------------------------------------------------------------------ query
    def select(self, table: str, params: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        self.calls.append(("select", table))
        params = dict(params or {})
        rows = [dict(r) for r in self.tables.get(table, []) if _matches(r, params)]
        rows = _apply_order(rows, params.get("order"))
        if params.get("limit"):
            rows = rows[: int(params["limit"])]
        return rows

    def insert(
        self,
        table: str,
        rows: Iterable[Mapping[str, Any]] | Mapping[str, Any],
        on_conflict: str | None = None,
        ignore_duplicates: bool = False,
    ) -> list[dict[str, Any]]:
        self.calls.append(("insert", table))
        if self.fail_on == "insert":
            from agent.supabase import SupabaseError

            raise SupabaseError("insert failed (fake)")
        payload = [dict(r) for r in (rows if isinstance(rows, (list, tuple)) else [rows])]
        bucket = self.tables.setdefault(table, [])
        written: list[dict[str, Any]] = []
        for row in payload:
            row.setdefault("id", next(self._ids))
            if table == "inbox":
                row.setdefault("processed", False)  # DB default
            if table == "memory_entries" and not row.get("created_at"):
                n = row["id"]
                row["created_at"] = f"2026-01-01T00:{n // 60:02d}:{n % 60:02d}+00:00"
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
        return written

    def update(
        self, table: str, params: Mapping[str, str], patch: Mapping[str, Any]
    ) -> list[dict[str, Any]]:
        self.calls.append(("update", table))
        touched = []
        for row in self.tables.get(table, []):
            if _matches(row, dict(params)):
                row.update(dict(patch))
                touched.append(dict(row))
        return touched

    def delete(self, table: str, params: Mapping[str, str]) -> None:
        self.calls.append(("delete", table))
        self.tables[table] = [
            row for row in self.tables.get(table, []) if not _matches(row, dict(params))
        ]


class FakeTelegram:
    """TelegramClient jaisa `send_message` + file download."""

    def __init__(
        self,
        fail: bool = False,
        files: dict[str, bytes] | None = None,
        fail_files: bool = False,
    ) -> None:
        self.sent: list[dict[str, Any]] = []
        self.fail = fail
        self.files = dict(files or {})
        self.fail_files = fail_files

    def send_message(self, chat_id: int, text: str, reply_markup: Any = None, parse_mode: Any = None):
        if self.fail:
            from agent.telegram import TelegramError

            raise TelegramError("sendMessage: fake failure")
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return {"message_id": len(self.sent)}

    def get_file(self, file_id: str) -> str:
        from agent.telegram import TelegramError

        if self.fail_files or file_id not in self.files:
            raise TelegramError("getFile: fake failure")
        return f"fake/{file_id}"

    def download_file(self, file_path: str, limit: int = 20 * 1024 * 1024) -> bytes:
        from agent.telegram import TelegramError

        if self.fail_files:
            raise TelegramError("download: fake failure")
        return self.files.get(file_path.rsplit("/", 1)[-1], b"")

    @property
    def last_text(self) -> str:
        return self.sent[-1]["text"] if self.sent else ""


class FakeGithub:
    def __init__(self, fail: bool = False) -> None:
        self.calls: list[tuple[int, int]] = []
        self.fail = fail

    def dispatch(self, chat_id: int, update_id: int) -> dict[str, Any]:
        if self.fail:
            from dispatcher.main import DispatcherError

            raise DispatcherError("github down (fake)")
        self.calls.append((chat_id, update_id))
        return {"status": 204}


def inbox_row(update_id: int, chat_id: int, text: str = "hi", kind: str = "message", **extra: Any) -> dict:
    row = {
        "id": update_id,
        "update_id": update_id,
        "chat_id": chat_id,
        "kind": kind,
        "text": text,
        "callback_data": None,
    }
    row.update(extra)
    return row

"""Supabase (PostgREST) ka chhota client - sirf jo hum use karte hain.

Koi SDK nahi: plain HTTPS + JSON. Do keys ka farak yaad rakho:

  service key  - RLS bypass karti hai. Sirf GitHub Actions ke andar (secret).
  anon key     - RLS ke under chalti hai. Sirf dispatcher VM pe, aur wahan
                 `inbox` table me sirf INSERT ki policy hai (db/schema.sql).

Http call inject ki ja sakti hai (`http=`), isliye tests bina network chalte
hain.
"""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Iterable, Mapping

USER_AGENT = "personal-agent/0.2 (self-hosted)"

# http(method, url, headers, body_bytes, timeout) -> (status_code, text)
HttpCall = Callable[[str, str, dict[str, str], bytes | None, float], "tuple[int, str]"]


class SupabaseError(RuntimeError):
    """Supabase ne error diya (ya network fail hua)."""


def _default_http(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, str]:
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            detail = ""
        return exc.code, detail
    except urllib.error.URLError as exc:
        raise SupabaseError(f"Supabase tak nahi pahuncha: {exc.reason}") from None
    except (TimeoutError, socket.timeout):
        raise SupabaseError(f"Supabase ne {timeout:.0f}s me jawab nahi diya") from None


class SupabaseClient:
    def __init__(
        self,
        url: str,
        key: str,
        timeout: float = 20,
        http: HttpCall | None = None,
        table_prefix: str = "/rest/v1/",
    ):
        if not url or not key:
            raise SupabaseError("SUPABASE_URL aur key dono chahiye")
        self.url = url.rstrip("/")
        self.key = key
        self.timeout = timeout
        self._http = http or _default_http
        self._prefix = table_prefix

    # ------------------------------------------------------------------ core
    def _request(
        self,
        method: str,
        table: str,
        params: Mapping[str, str] | None = None,
        rows: Iterable[Mapping[str, Any]] | Mapping[str, Any] | None = None,
        prefer: str | None = None,
        as_list: bool = True,
    ) -> list[dict[str, Any]]:
        url = f"{self.url}{self._prefix}{table}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(dict(params))}"
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if prefer:
            headers["Prefer"] = prefer
        body = None
        if rows is not None:
            if as_list:
                payload = list(rows) if isinstance(rows, (list, tuple)) else [rows]
            else:
                # PATCH me PostgREST ek object leta hai, array nahi.
                payload = dict(rows) if not isinstance(rows, (list, tuple)) else dict(rows[0])
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        status, text = self._http(method, url, headers, body, self.timeout)
        if status >= 300:
            raise SupabaseError(f"{method} {table}: HTTP {status} {_short_error(text)}")
        if not text.strip():
            return []
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            raise SupabaseError(f"{method} {table}: JSON nahi mila") from None
        if isinstance(data, dict):
            return [data]
        return data if isinstance(data, list) else []

    # --------------------------------------------------------------- queries
    def select(self, table: str, params: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        return self._request("GET", table, params=params)

    def insert(
        self,
        table: str,
        rows: Iterable[Mapping[str, Any]] | Mapping[str, Any],
        on_conflict: str | None = None,
        ignore_duplicates: bool = False,
    ) -> list[dict[str, Any]]:
        params = {"on_conflict": on_conflict} if on_conflict else None
        if ignore_duplicates:
            prefer = "resolution=ignore-duplicates,return=representation"
        elif on_conflict:
            # upsert: same key mila to row update ho jaaye
            prefer = "resolution=merge-duplicates,return=representation"
        else:
            prefer = "return=representation"
        return self._request("POST", table, params=params, rows=rows, prefer=prefer)

    def update(
        self,
        table: str,
        params: Mapping[str, str],
        patch: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        return self._request(
            "PATCH",
            table,
            params=params,
            rows=dict(patch),
            prefer="return=representation",
            as_list=False,
        )

    def delete(self, table: str, params: Mapping[str, str]) -> None:
        self._request("DELETE", table, params=params, prefer="return=minimal")


def _short_error(text: str) -> str:
    """Postgres ka error message nikaalo, bahut lamba na ho."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text[:300]
    if isinstance(data, dict):
        parts = [str(data.get(k)) for k in ("message", "details", "hint", "code") if data.get(k)]
        if parts:
            return " | ".join(parts)[:300]
    return text[:300]

"""Chhota HTTP helper (stdlib urllib) - sirf JSON POST/GET ke liye."""

from __future__ import annotations

import json
import socket
import urllib.error
import urllib.request
from typing import Any, Mapping

from .base import ModelError

USER_AGENT = "personal-agent/0.1 (self-hosted)"


def post_json(
    url: str,
    payload: Mapping[str, Any],
    headers: Mapping[str, str] | None = None,
    timeout: float = 60,
) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    all_headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    }
    if headers:
        all_headers.update(headers)
    request = urllib.request.Request(url, data=body, headers=all_headers, method="POST")
    return _read_json(request, url, timeout)


def get_json(
    url: str,
    headers: Mapping[str, str] | None = None,
    timeout: float = 60,
) -> dict[str, Any]:
    all_headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if headers:
        all_headers.update(headers)
    request = urllib.request.Request(url, headers=all_headers, method="GET")
    return _read_json(request, url, timeout)


def _read_json(request: urllib.request.Request, url: str, timeout: float) -> dict[str, Any]:
    host = url.split("//", 1)[-1].split("/", 1)[0]
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")[:600]
        except Exception:  # noqa: BLE001 - error body optional hai
            detail = ""
        raise ModelError(f"{host} ne HTTP {exc.code} diya: {detail or exc.reason}") from None
    except urllib.error.URLError as exc:
        raise ModelError(f"{host} tak nahi pahunch paya: {exc.reason}") from None
    except (TimeoutError, socket.timeout):
        raise ModelError(f"{host} ne {timeout:.0f}s me jawab nahi diya") from None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        raise ModelError(f"{host} ne JSON nahi bheja: {raw[:200]!r}") from None
    if not isinstance(data, dict):
        raise ModelError(f"{host} ne ajeeb jawab diya (JSON object nahi)")
    return data

"""Telegram Bot API client - sirf long polling, koi webhook nahi.

Long polling ka fayda: server pe public port / domain / SSL ki zarurat nahi.
Bas outbound HTTPS chahiye, jo har VM pe hota hai.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping

MAX_MESSAGE_CHARS = 4000  # Telegram limit 4096, thoda margin


class TelegramError(RuntimeError):
    """Telegram API call fail hui."""


def split_message(text: str, limit: int = MAX_MESSAGE_CHARS) -> list[str]:
    """Lambe message ko todta hai - line boundary pe, warna hard cut."""
    text = text or ""
    if len(text) <= limit:
        return [text] if text else []
    chunks: list[str] = []
    remaining = text
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = window.rfind("\n")
        if cut < limit // 2:
            cut = window.rfind(" ")
        if cut < limit // 2:
            cut = limit
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip("\n")
    if remaining:
        chunks.append(remaining)
    return chunks


def normalise_update(update: Mapping[str, Any]) -> dict[str, Any] | None:
    """Telegram update -> wahi chhota dict jo worker ko chahiye.

    Sirf text messages aur inline-button (callback_query) chalte hain. Baaki
    (photo, voice, sticker...) ke liye None.
    """
    try:
        update_id = int(update.get("update_id"))
    except (TypeError, ValueError):
        return None

    message = update.get("message")
    if isinstance(message, Mapping):
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        text = message.get("text")
        if chat_id is None or not isinstance(text, str) or not text.strip():
            return None
        return {
            "update_id": update_id,
            "chat_id": int(chat_id),
            "kind": "message",
            "text": text[:8000],
            "callback_data": None,
        }

    callback = update.get("callback_query")
    if isinstance(callback, Mapping):
        cb_message = callback.get("message") or {}
        chat = cb_message.get("chat") or {}
        chat_id = chat.get("id")
        data = callback.get("data")
        if chat_id is None or not isinstance(data, str):
            return None
        return {
            "update_id": update_id,
            "chat_id": int(chat_id),
            "kind": "callback",
            "text": None,
            "callback_data": data[:200],
        }
    return None


class TelegramClient:
    def __init__(self, token: str, base_url: str = "https://api.telegram.org", timeout: float = 60):
        if not token:
            raise TelegramError("TELEGRAM_BOT_TOKEN khaali hai")
        self.token = token
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    # ------------------------------------------------------------------ core
    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        url = f"{self.base_url}/bot{self.token}/{method}"
        data = urllib.parse.urlencode(_flatten(params or {})).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                raw = response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")[:400]
            except Exception:  # noqa: BLE001
                pass
            raise TelegramError(f"{method}: HTTP {exc.code} {body}".strip()) from None
        except urllib.error.URLError as exc:
            raise TelegramError(f"{method}: network error: {exc.reason}") from None
        except (TimeoutError, OSError) as exc:
            raise TelegramError(f"{method}: {exc}") from None
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            raise TelegramError(f"{method}: Telegram ne JSON nahi bheja") from None
        if not payload.get("ok"):
            description = payload.get("description") or "unknown error"
            raise TelegramError(f"{method}: {description}")
        return payload.get("result")

    # --------------------------------------------------------------- methods
    def get_updates(self, offset: int = 0, timeout: int = 50) -> list[dict[str, Any]]:
        result = self.call(
            "getUpdates",
            {"offset": offset, "timeout": timeout, "allowed_updates": ["message", "callback_query"]},
            timeout=timeout + 15,
        )
        return result or []

    def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        parse_mode: str | None = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_markup:
            params["reply_markup"] = reply_markup
        if parse_mode:
            params["parse_mode"] = parse_mode
        return self.call("sendMessage", params) or {}

    def answer_callback_query(self, callback_id: str, text: str = "") -> None:
        params: dict[str, Any] = {"callback_query_id": callback_id}
        if text:
            params["text"] = text
        self.call("answerCallbackQuery", params)

    def set_my_commands(self, commands: list[tuple[str, str]]) -> None:
        self.call("setMyCommands", {"commands": [{"command": c, "description": d} for c, d in commands]})


def _flatten(params: dict[str, Any]) -> dict[str, str]:
    """Nested dict/list ko Telegram ke form fields me badlo (JSON strings)."""
    flat: dict[str, str] = {}
    for key, value in params.items():
        if isinstance(value, (dict, list)):
            flat[key] = json.dumps(value, ensure_ascii=False)
        elif isinstance(value, bool):
            flat[key] = "true" if value else "false"
        else:
            flat[key] = str(value)
    return flat

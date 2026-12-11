"""Bot: Telegram updates padho, runtime ko do, jawab bhejo.

Sirf allowlisted chat ids baat kar sakte hain. List khaali ho to bot kisi ko
kaam nahi karne deta - wo bas uska chat id bata deta hai, taaki owner use
.env me daal sake.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .logs import log_event
from .policy import TIER_STRANGER, Policy, build_policy, stranger_reply
from .models.base import ModelError
from .runtime import AgentReply, AgentRuntime
from .telegram import TelegramError, split_message

HELP_TEXT = """Main aapka personal agent hoon. Seedha message karo, main jawab dunga.

Commands:
/start - shuru karo
/help - ye list
/reset - is chat ki history bhool jao
/memory - yaad rakhi baatein dekho
/status - kaunsa model, kaunsa workspace

Main kar sakta hoon: web page padhna, headless browser se page kholna,
apne workspace me file likhna/padhna, aur permanent memory me baat save karna.

Jo main nahi kar sakta: kisi ko message/email bhejna, paisa kharch karna,
ya kisi account me login karna - wo abhi v1 me nahi hai."""

NOT_ALLOWED_TEXT = (
    "Ye bot private hai.\n\n"
    "Aapka chat id: {chat_id}\n\n"
    "Owner: ye id .env me TELEGRAM_ALLOWED_CHAT_IDS={chat_id} daal ke service restart karo."
)

CONFIRM_KEYBOARD = {
    "inline_keyboard": [
        [
            {"text": "Haan, chalao", "callback_data": "confirm:yes"},
            {"text": "Nahi, cancel", "callback_data": "confirm:no"},
        ]
    ]
}


class Bot:
    def __init__(
        self,
        config: Config,
        runtime: AgentRuntime,
        telegram: Any,
        logger: logging.Logger | None = None,
        clock: Callable[[], float] = time.time,
    ):
        self.config = config
        self.runtime = runtime
        self.telegram = telegram
        self.logger = logger or logging.getLogger("agent.bot")
        self.clock = clock
        self.started_at = clock()
        # Config hi sach hai: bot apni policy banata hai aur runtime ko wahi deta
        # hai, taaki "kaun baat kar sakta hai" aur "kaun tool chala sakta hai"
        # ek hi jagah se aaye.
        self.policy: Policy = build_policy(
            owners=config.allowed_chat_ids,
            trusted=config.trusted_chat_ids,
            trusted_tools=config.trusted_tools or None,
        )
        self.runtime.policy = self.policy
        self._noticed: dict[int, str] = {}  # stranger -> date (din me ek notice)
        self._offset = 0
        self._state_path = Path(config.state_file)
        self._load_offset()

    # --------------------------------------------------------------- polling
    def run_forever(self) -> None:
        log_event(self.logger, "bot_started", **self.config.summary())
        backoff = 1.0
        while True:
            try:
                updates = self.telegram.get_updates(self._offset, timeout=self.config.poll_timeout)
                backoff = 1.0
            except TelegramError as exc:
                log_event(self.logger, "poll_failed", error=str(exc), retry_in=int(backoff))
                time.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            if not updates:
                time.sleep(0.3)
                continue
            for update in updates:
                try:
                    self._offset = max(self._offset, int(update.get("update_id", 0)) + 1)
                except (TypeError, ValueError):
                    pass
                try:
                    self.handle_update(update)
                except Exception as exc:  # noqa: BLE001 - ek update se loop na mare
                    log_event(
                        self.logger,
                        "update_failed",
                        error=f"{type(exc).__name__}: {exc}",
                    )
            self._save_offset()

    # ---------------------------------------------------------------- update
    def handle_update(self, update: dict[str, Any]) -> None:
        if "message" in update:
            self._handle_message(update["message"])
        elif "callback_query" in update:
            self._handle_callback(update["callback_query"])
        else:
            log_event(self.logger, "update_ignored", keys=sorted(update))

    def _handle_message(self, message: dict[str, Any]) -> None:
        chat = message.get("chat") or {}
        chat_id = chat.get("id")
        text = (message.get("text") or "").strip()
        if chat_id is None:
            return
        if self.policy.tier(chat_id) == TIER_STRANGER:
            self._handle_stranger(chat_id, text)
            return
        if not text:
            self._send(chat_id, "Abhi sirf text message samajh sakta hoon (v1 me voice/photo nahi).")
            return
        log_event(self.logger, "inbound", chat_id=chat_id, chars=len(text))
        if text.startswith("/"):
            self._handle_command(chat_id, text)
            return
        try:
            reply = self.runtime.handle_user_message(chat_id, text)
        except ModelError as exc:
            log_event(self.logger, "model_error", chat_id=chat_id, error=str(exc))
            self._send(chat_id, f"Model se baat nahi bani: {exc}")
            return
        self._send_reply(chat_id, reply)

    def _handle_callback(self, callback: dict[str, Any]) -> None:
        callback_id = callback.get("id")
        data = (callback.get("data") or "").strip()
        message = callback.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        if callback_id:
            try:
                self.telegram.answer_callback_query(callback_id)
            except TelegramError as exc:
                log_event(self.logger, "callback_answer_failed", error=str(exc))
        if chat_id is None:
            return
        if self.policy.tier(chat_id) == TIER_STRANGER:
            self._handle_stranger(chat_id, data)
            return
        if not data.startswith("confirm:"):
            log_event(self.logger, "callback_ignored", data=data[:40])
            return
        approved = data.split(":", 1)[1] == "yes"
        try:
            reply = self.runtime.handle_confirmation(chat_id, approved)
        except ModelError as exc:
            log_event(self.logger, "model_error", chat_id=chat_id, error=str(exc))
            self._send(chat_id, f"Model se baat nahi bani: {exc}")
            return
        self._send_reply(chat_id, reply)

    # --------------------------------------------------------------- commands
    def _handle_command(self, chat_id: int, text: str) -> None:
        command = text.split()[0].lower().split("@")[0]
        if command == "/start":
            self._send(chat_id, f"Namaste. Main chalu hoon.\nAapka chat id: {chat_id}\n\n" + HELP_TEXT)
        elif command == "/help":
            self._send(chat_id, HELP_TEXT)
        elif command == "/reset":
            self.runtime.reset(chat_id)
            self._send(chat_id, "Theek hai, is chat ki history bhool gaya. Memory file waisi hi hai.")
        elif command == "/memory":
            self._send(chat_id, self._memory_text())
        elif command == "/status":
            self._send(chat_id, self._status_text())
        else:
            self._send(chat_id, "Aisa command nahi hai. /help dekho.")

    def _memory_text(self) -> str:
        memory = getattr(self.runtime, "memory", None)
        if memory is None:
            return "Memory on nahi hai."
        entries = memory.recent(10)
        stats = memory.stats()
        if not entries:
            return "Memory khaali hai."
        lines = [f"Memory: {stats['entries']} entries. Last {len(entries)}:"]
        for entry in entries:
            body = entry.text.replace("\n", " ")
            if len(body) > 200:
                body = body[:200] + "..."
            lines.append(f"- ({entry.ts[:16]}) {body}")
        return "\n".join(lines)

    def _status_text(self) -> str:
        info = self.config.summary()
        uptime = int(self.clock() - self.started_at)
        lines = [
            f"Provider: {info['provider']}",
            f"Model: {info['model'] or '(set nahi)'}",
            f"Workspace: {info['workspace']}",
            f"Tools: {', '.join(self.runtime.registry.names())}",
            f"Uptime: {uptime // 3600}h {(uptime % 3600) // 60}m",
        ]
        return "\n".join(lines)

    # ------------------------------------------------------------------ send
    def _send_reply(self, chat_id: int, reply: AgentReply) -> None:
        if reply.pending is not None:
            self._send(chat_id, reply.text, reply_markup=CONFIRM_KEYBOARD)
            return
        self._send(chat_id, reply.text)

    def _send(self, chat_id: int, text: str, reply_markup: dict[str, Any] | None = None) -> None:
        chunks = split_message(text) or ["(khaali jawab)"]
        for index, chunk in enumerate(chunks):
            markup = reply_markup if index == len(chunks) - 1 else None
            try:
                self.telegram.send_message(chat_id, chunk, reply_markup=markup)
            except TelegramError as exc:
                log_event(self.logger, "send_failed", chat_id=chat_id, error=str(exc))
                return

    # -------------------------------------------------------------- stranger
    def _handle_stranger(self, chat_id: int, text: str) -> None:
        """Koi aur likhta hai: canned jawab, aur owner ko din me ek line."""
        log_event(self.logger, "stranger_blocked", chat_id=chat_id)
        self._send(chat_id, stranger_reply(self.config.allowed_chat_ids, int(chat_id)))
        today = time.strftime("%Y-%m-%d", time.gmtime())
        if self._noticed.get(int(chat_id)) == today:
            return
        self._noticed[int(chat_id)] = today
        snippet = " ".join((text or "").split())[:80] or "(khaali message)"
        for owner in self.config.allowed_chat_ids:
            self._send(owner, f"Naya chat {chat_id} ne likha: {snippet}")

    # ----------------------------------------------------------------- state
    def _allowed(self, chat_id: int) -> bool:
        return self.policy.tier(chat_id) != TIER_STRANGER

    def _load_offset(self) -> None:
        try:
            data = json.loads(self._state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        offset = data.get("offset")
        if isinstance(offset, int):
            self._offset = offset

    def _save_offset(self) -> None:
        try:
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(json.dumps({"offset": self._offset}), encoding="utf-8")
        except OSError as exc:
            log_event(self.logger, "state_save_failed", error=str(exc))

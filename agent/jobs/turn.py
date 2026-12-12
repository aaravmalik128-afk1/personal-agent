"""Ek agent turn - GitHub Actions ke andar.

Flow:
  1. `inbox` se ek row claim karo (dispatcher ne wahan likha tha)
  2. `conversations` se us chat ki history + pending confirmation laao
  3. v1 ka AgentRuntime chalao (same tools, same safety gate)
  4. jawab Telegram pe bhejo
  5. history/pending wapas `conversations` me likho, inbox row delete karo

Kuch bhi model-related yahan nahi hota; dispatcher sirf dispatch karta hai.

Chalane ke tareeke:
    python -m agent.jobs.turn              # UPDATE_ID env se ek row
    python -m agent.jobs.turn --drain      # jo bhi pending ho, sabse purana pehle

UPDATE_ID na mile to drain hi hota hai (scheduled run ke liye yahi chahiye).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Sequence

from ..bot import CONFIRM_KEYBOARD
from ..config import Config, ConfigError
from ..logs import log_event, setup_logging
from ..memory import MemoryStore
from ..recall import Document, Recaller
from ..models import build_provider
from ..policy import TIER_STRANGER, Policy, build_policy, stranger_reply
from ..media import (
    MediaTooBig,
    MediaUnsupported,
    describe_photo,
    provider_supports_media,
    transcribe_voice,
)
from ..models.base import Message, ModelError, Provider
from ..runtime import AgentReply, AgentRuntime
from ..state import open_state, state_label
from ..store import (
    INBOX_TABLE,
    BotState,
    TaskStore,
    ConversationState,
    ConversationStore,
    SupabaseMemory,
)
from ..supabase import SupabaseError
from ..telegram import TelegramClient, TelegramError, split_message
from ..tools import build_default_registry

DRAIN_BATCH = 5


OWNER_KEY = "owner_chat_id"


@dataclass
class JobContext:
    config: Config
    supabase: Any
    conversations: ConversationStore
    memory: SupabaseMemory
    telegram: Any
    runtime: AgentRuntime
    logger: logging.Logger
    state: BotState | None = None
    policy: Policy | None = None

    @property
    def bot_state(self) -> BotState:
        if self.state is None:
            self.state = BotState(self.supabase)
        return self.state

    def effective_policy(self) -> Policy:
        """Config se policy; ek hi jagah se sab tier decisions."""
        if self.policy is None:
            self.policy = build_policy(
                owners=self.config.allowed_chat_ids or stored_owner(self.bot_state),
                trusted=self.config.trusted_chat_ids,
                trusted_tools=self.config.trusted_tools or None,
            )
        return self.policy

    def bind_owner_if_needed(self, chat_id: int) -> int | None:
        """Koi owner na ho to pehla message karne wale ko owner banao.

        Chat id state store me save hoti hai (aur wahin se agli baar padhi
        jaati hai), isliye binding ek baar hoti hai aur kabhi badalti nahi.
        Save fail ho to owner nahi banate - fail closed, warna har run me naya
        owner ban jaata.
        """
        if self.effective_policy().owners:
            return None
        if not self.config.owner_autobind:
            return None
        try:
            chat_id = int(chat_id)
        except (TypeError, ValueError):
            return None
        try:
            self.bot_state.set(OWNER_KEY, chat_id)
        except SupabaseError as exc:
            log_event(self.logger, "owner_bind_failed", chat_id=chat_id, error=str(exc))
            return None
        self.effective_policy().owners.add(chat_id)
        log_event(self.logger, "owner_bound", chat_id=chat_id)
        return chat_id


def stored_owner(state: BotState) -> list[int]:
    """State me pehle se bound owner (ho to), warna khaali list."""
    try:
        value = state.get(OWNER_KEY)
    except SupabaseError as exc:  # pragma: no cover - backend down
        log_event(logging.getLogger("agent.job"), "owner_read_failed", error=str(exc))
        return []
    if value in (None, ""):
        return []
    try:
        return [int(value)]
    except (TypeError, ValueError):
        return []


def build_context(env: Mapping[str, str] | None = None, telegram: Any = None) -> JobContext:
    """Env se poora context banao. Tests isi ko fake telegram/store ke saath use karte hain."""
    values = dict(os.environ if env is None else env)
    config = Config.from_mapping(values)
    config.validate(require_telegram=True)
    config.prepare()

    # State: Supabase (agar keys di hain) warna repo ki state file.
    supabase = open_state(values, timeout=float(values.get("SUPABASE_TIMEOUT") or 20))
    conversations = ConversationStore(supabase)
    memory = SupabaseMemory(supabase)
    tasks = TaskStore(supabase)
    provider: Provider = build_provider(config)
    bot_state = BotState(supabase)
    # Owner: secret me diya hua, ya state me pehle se bound (autobind).
    policy = build_policy(
        owners=config.allowed_chat_ids or stored_owner(bot_state),
        trusted=config.trusted_chat_ids,
        trusted_tools=config.trusted_tools or None,
    )
    # Recall: notes (memory_entries) + purane chats (conversations), ek ranking.
    recaller = Recaller(
        notes_provider=lambda: [
            Document(kind="note", text=entry.text, ts=entry.ts) for entry in memory.entries()
        ],
        chats_provider=lambda: conversations.documents(),
    )
    registry = build_default_registry(
        workspace=config.workspace_dir,
        memory=memory,  # type: ignore[arg-type] - same interface as MemoryStore
        extra_confirm=config.extra_confirm_tools,
        recaller=recaller,
        tasks=tasks,
    )
    runtime = AgentRuntime(
        provider=provider,
        registry=registry,
        memory=memory,  # type: ignore[arg-type]
        max_steps=config.max_steps,
        history_limit=config.history_limit,
        memory_in_prompt=config.memory_in_prompt,
        policy=policy,
    )
    telegram = telegram or TelegramClient(config.telegram_bot_token, timeout=30)
    logging.getLogger("agent.job").info(
        "context_ready state=%s owners=%s provider=%s",
        state_label(supabase),
        sorted(policy.owners),
        config.model_provider,
    )
    return JobContext(
        config=config,
        supabase=supabase,
        conversations=conversations,
        memory=memory,
        telegram=telegram,
        runtime=runtime,
        logger=logging.getLogger("agent.job"),
        state=bot_state,
        policy=policy,
    )


# --------------------------------------------------------------------- inbox
def fetch_row(ctx: JobContext, update_id: int) -> dict[str, Any] | None:
    rows = ctx.supabase.select(
        INBOX_TABLE,
        {"update_id": f"eq.{int(update_id)}", "select": "*", "limit": "1"},
    )
    return rows[0] if rows else None


def claim_row(ctx: JobContext, row: dict[str, Any]) -> bool:
    """Row ko atomically claim karo. Doosra run pehle claim kar chuka to False."""
    claimed = ctx.supabase.update(
        INBOX_TABLE,
        {"id": f"eq.{row['id']}", "processed": "eq.false"},
        {"processed": True},
    )
    return bool(claimed)


def release_row(ctx: JobContext, row: dict[str, Any]) -> None:
    """Fail hone pe row wapas khol do, taaki drain dobara try kar sake."""
    try:
        ctx.supabase.update(INBOX_TABLE, {"id": f"eq.{row['id']}"}, {"processed": False})
    except SupabaseError as exc:  # pragma: no cover - best effort
        log_event(ctx.logger, "release_failed", error=str(exc))


def delete_row(ctx: JobContext, row: dict[str, Any]) -> None:
    try:
        ctx.supabase.delete(INBOX_TABLE, {"id": f"eq.{row['id']}"})
    except SupabaseError as exc:  # pragma: no cover - best effort
        log_event(ctx.logger, "inbox_delete_failed", error=str(exc))


def pending_rows(ctx: JobContext, limit: int = DRAIN_BATCH) -> list[dict[str, Any]]:
    return ctx.supabase.select(
        INBOX_TABLE,
        {
            "processed": "eq.false",
            "select": "id,update_id,chat_id,kind,text,callback_data",
            "order": "id.asc",
            "limit": str(limit),
        },
    )


# ---------------------------------------------------------------------- send
def send_reply(ctx: JobContext, chat_id: int, reply: AgentReply) -> None:
    markup = CONFIRM_KEYBOARD if reply.pending is not None else None
    chunks = split_message(reply.text) or ["(khaali jawab)"]
    for index, chunk in enumerate(chunks):
        last = index == len(chunks) - 1
        ctx.telegram.send_message(chat_id, chunk, reply_markup=markup if last else None)


# ------------------------------------------------------------ strangers etc.
def notify_owner(ctx: JobContext, chat_id: int, text: str) -> None:
    """Owner ko ek line: kisi aur ne likha. Din me ek baar per chat."""
    key = f"stranger_notice:{chat_id}"
    today = datetime.now(timezone.utc).date().isoformat()
    try:
        if ctx.bot_state.get(key) == today:
            return
        ctx.bot_state.set(key, today)
    except SupabaseError as exc:  # pragma: no cover - notice best-effort
        log_event(ctx.logger, "notice_state_failed", error=str(exc))

    snippet = " ".join((text or "").split())[:80] or "(khaali message)"
    line = f"Naya chat {chat_id} ne likha: {snippet}"
    for owner in sorted(ctx.effective_policy().owners):
        try:
            ctx.telegram.send_message(owner, line)
        except TelegramError as exc:
            log_event(ctx.logger, "notice_send_failed", error=str(exc))


def handle_stranger(ctx: JobContext, row: dict[str, Any]) -> str:
    chat_id = int(row.get("chat_id") or 0)
    log_event(ctx.logger, "stranger_blocked", chat_id=chat_id, update_id=row.get("update_id"))
    try:
        ctx.telegram.send_message(chat_id, stranger_reply(ctx.config.allowed_chat_ids, chat_id))
    except TelegramError as exc:
        log_event(ctx.logger, "send_failed", error=str(exc))
    notify_owner(ctx, chat_id, str(row.get("text") or row.get("callback_data") or ""))
    return "stranger"


# --------------------------------------------------------------------- media
MEDIA_UNSUPPORTED_REPLY = (
    "Voice note aur photo abhi support nahi karta. MODEL_PROVIDER=gemini rakho "
    "to dono chal jaayenge, ya phir text me likh do."
)


def prepare_media(
    ctx: JobContext, kind: str, file_id: str, caption: str, mime_type: str
) -> tuple[str | None, str | None]:
    """(text jo runtime ko jaaye, ya seedha jawab). Ek hi jagah media logic."""
    provider = ctx.runtime.provider
    if not provider_supports_media(provider):
        return None, MEDIA_UNSUPPORTED_REPLY
    try:
        file_path = ctx.telegram.get_file(file_id)
        data = ctx.telegram.download_file(file_path)
    except TelegramError as exc:
        log_event(ctx.logger, "media_download_failed", kind=kind, error=str(exc))
        return None, f"File download nahi hui: {exc}"
    try:
        if kind == "voice":
            transcript = transcribe_voice(provider, data, mime_type or "audio/ogg")
            if not transcript:
                return None, "Voice note khaali lagta hai - kuch sunai nahi diya."
            return f"[voice note] {transcript}", None
        return None, describe_photo(provider, data, mime_type or "image/jpeg", caption or "")
    except (MediaTooBig, MediaUnsupported) as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001 - media failure turn ko na tode
        log_event(
            ctx.logger, "media_model_error", kind=kind, error=f"{type(exc).__name__}: {exc}"
        )
        return None, f"Model se baat nahi bani: {exc}"


# --------------------------------------------------------------------- turn
def conversation_turn(
    ctx: JobContext,
    chat_id: int,
    update_id: int,
    kind: str = "message",
    text: str = "",
    callback_data: str | None = None,
    file_id: str | None = None,
    caption: str | None = None,
    mime_type: str | None = None,
) -> tuple[str, AgentReply | None]:
    """Ek turn chalao aur state save karo. Status: ok | duplicate | model-error | send-failed.

    Inbox wala raasta (dispatcher) aur polling wala raasta - dono yahi use karte hain.
    """
    state: ConversationState = ctx.conversations.load(chat_id)
    if update_id and update_id <= state.last_update_id:
        log_event(ctx.logger, "duplicate_update", update_id=update_id, last=state.last_update_id)
        return "duplicate", None

    ctx.runtime.import_history(chat_id, state.messages)
    ctx.runtime.import_pending(chat_id, state.pending)

    # Photo / voice note: pehle text banao, phir normal turn.
    if kind in {"voice", "photo"} and file_id:
        prepared, direct = prepare_media(ctx, kind, file_id, caption or "", mime_type or "")
        if direct is not None:
            history = ctx.runtime.history(chat_id)
            history.append(Message.user(f"[{kind}] {caption or file_id}"))
            history.append(Message.assistant(direct))
            try:
                ctx.telegram.send_message(chat_id, direct)
            except TelegramError as exc:
                log_event(ctx.logger, "send_failed", error=str(exc))
                return "send-failed", None
            ctx.conversations.save(chat_id, history, None, update_id)
            log_event(ctx.logger, "media_replied", kind=kind, chars=len(direct))
            return "ok", AgentReply(text=direct)
        text = prepared or ""

    try:
        if kind == "callback":
            approved = str(callback_data or "") == "confirm:yes"
            reply = ctx.runtime.handle_confirmation(chat_id, approved)
        else:
            reply = ctx.runtime.handle_user_message(chat_id, str(text or ""))
    except ModelError as exc:
        log_event(ctx.logger, "model_error", chat_id=chat_id, error=str(exc))
        # History bacha lo (user ka message usme hai), phir user ko batao.
        ctx.conversations.save(
            chat_id,
            ctx.runtime.history(chat_id),
            ctx.runtime.export_pending(chat_id),
            update_id,
        )
        try:
            ctx.telegram.send_message(chat_id, f"Model se baat nahi bani: {exc}")
        except TelegramError as send_exc:
            log_event(ctx.logger, "send_failed", error=str(send_exc))
            return "model-error-send-failed", None
        return "model-error", None

    try:
        send_reply(ctx, chat_id, reply)
    except TelegramError as exc:
        log_event(ctx.logger, "send_failed", chat_id=chat_id, error=str(exc))
        return "send-failed", None

    ctx.conversations.save(
        chat_id,
        ctx.runtime.history(chat_id),
        ctx.runtime.export_pending(chat_id),
        update_id,
    )
    log_event(
        ctx.logger,
        "turn_ok",
        chat_id=chat_id,
        update_id=update_id,
        kind=kind,
        pending=reply.pending is not None,
        chars=len(reply.text),
    )
    return "ok", reply


def process_row(ctx: JobContext, row: dict[str, Any]) -> str:
    """Ek inbox row process karo (dispatcher ka fast path)."""
    chat_id = int(row.get("chat_id") or 0)
    update_id = int(row.get("update_id") or 0)
    ctx.bind_owner_if_needed(chat_id)

    if ctx.effective_policy().tier(chat_id) == TIER_STRANGER:
        delete_row(ctx, row)
        return handle_stranger(ctx, row)

    if not claim_row(ctx, row):
        log_event(ctx.logger, "already_claimed", update_id=update_id)
        return "already-claimed"

    status, _reply = conversation_turn(
        ctx,
        chat_id,
        update_id,
        kind=str(row.get("kind") or "message"),
        text=str(row.get("text") or ""),
        callback_data=row.get("callback_data"),
        file_id=row.get("file_id"),
        caption=row.get("caption"),
        mime_type=row.get("mime_type"),
    )
    if status == "send-failed":
        release_row(ctx, row)
        return status
    delete_row(ctx, row)
    return status


def process_update(ctx: JobContext, row: dict[str, Any]) -> str:
    """Ek getUpdates wala update process karo (polling - primary path)."""
    chat_id = int(row.get("chat_id") or 0)
    ctx.bind_owner_if_needed(chat_id)
    if ctx.effective_policy().tier(chat_id) == TIER_STRANGER:
        return handle_stranger(ctx, row)
    status, _reply = conversation_turn(
        ctx,
        chat_id,
        int(row.get("update_id") or 0),
        kind=str(row.get("kind") or "message"),
        text=str(row.get("text") or ""),
        callback_data=row.get("callback_data"),
        file_id=row.get("file_id"),
        caption=row.get("caption"),
        mime_type=row.get("mime_type"),
    )
    return status


def run(env: Mapping[str, str] | None = None, update_id: int | None = None, drain: bool = False) -> int:
    values = dict(os.environ if env is None else env)
    setup_logging(values.get("LOG_LEVEL", "INFO"), values.get("LOG_FORMAT", "json"))
    logger = logging.getLogger("agent.job")

    try:
        ctx = build_context(values)
    except (ConfigError, ModelError, SupabaseError) as exc:
        log_event(logger, "job_setup_failed", error=str(exc))
        print(f"setup failed: {exc}", file=sys.stderr)
        return 2

    if update_id is None:
        raw = (values.get("UPDATE_ID") or "").strip()
        if raw.isdigit():
            update_id = int(raw)

    if update_id is not None:
        row = fetch_row(ctx, update_id)
        if row is None:
            log_event(logger, "inbox_row_missing", update_id=update_id)
            return 0
        status = process_row(ctx, row)
        return 0 if status in {"ok", "duplicate", "already-claimed", "blocked", "stranger", "model-error"} else 1

    rows = pending_rows(ctx, DRAIN_BATCH)
    log_event(logger, "drain_start", rows=len(rows))
    failures = 0
    for row in rows:
        status = process_row(ctx, row)
        if status not in {"ok", "duplicate", "already-claimed", "blocked", "stranger", "model-error"}:
            failures += 1
    return 1 if failures else 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent.jobs.turn", description="Ek agent turn chalao.")
    parser.add_argument("--drain", action="store_true", help="jo bhi pending hai, sab chalao")
    parser.add_argument("--update-id", type=int, default=None, help="sirf ye update process karo")
    parser.add_argument("--print-config", action="store_true", help="config summary print karo")
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.print_config:
        values = dict(os.environ)
        try:
            config = Config.from_mapping(values)
        except ConfigError as exc:
            print(f"config error: {exc}", file=sys.stderr)
            return 2
        info = config.summary()
        info["mode"] = "drain" if args.drain else "single"
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0

    return run(update_id=args.update_id, drain=args.drain)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

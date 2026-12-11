"""Poll mode (primary path): GitHub Actions har 5 minute pe Telegram khud poochta hai.

Yahan koi webhook nahi, koi server nahi, koi public URL nahi. Job chalta hai,
Telegram se `getUpdates` karta hai, jo naya mila use process karta hai, offset
Supabase me save karta hai, aur band ho jaata hai.

    python -m agent.jobs.poll

Do baatein dhyan se:
  * Agar bot pe koi webhook set hai to Telegram getUpdates mana kar deta hai
    (HTTP 409). Webhook hatao: `deleteWebhook`.
  * Offset har message ke baad save hota hai. Crash ho jaaye to agla run wahi
    message dobara uthaayega, par `conversations.last_update_id` use duplicate
    samajh ke skip kar deta hai - isliye double jawab nahi jaata.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Any, Mapping, Sequence

from ..config import ConfigError
from ..logs import log_event, setup_logging
from ..models.base import ModelError
from ..store import BotState
from ..supabase import SupabaseError
from ..telegram import TelegramError, normalise_update
from .task import run_tasks
from .turn import JobContext, build_context, process_update

OFFSET_KEY = "telegram_offset"
POLL_LIMIT = 20            # ek getUpdates call me kitne
MAX_UPDATES_PER_RUN = 40   # ek run me kitne process karein (spam se bachne ke liye)

WEBHOOK_HINT = (
    "Telegram getUpdates mana kar raha hai - bot pe webhook set hai. Hatao: "
    "curl -X POST 'https://api.telegram.org/bot<TOKEN>/deleteWebhook'"
)

OK_STATUSES = {"ok", "duplicate", "blocked", "stranger", "model-error"}


def fetch_updates(ctx: JobContext, offset: int, limit: int = POLL_LIMIT) -> list[dict[str, Any]]:
    """getUpdates (short poll, timeout 0 - hum khud 5 min me aate hain)."""
    return ctx.telegram.get_updates(offset, timeout=0)[:limit]


def run(env: Mapping[str, str] | None = None) -> int:
    values = dict(os.environ if env is None else env)
    setup_logging(values.get("LOG_LEVEL", "INFO"), values.get("LOG_FORMAT", "json"))
    logger = logging.getLogger("agent.poll")

    try:
        ctx = build_context(values)
    except (ConfigError, ModelError, SupabaseError) as exc:
        log_event(logger, "poll_setup_failed", error=str(exc))
        print(f"setup failed: {exc}", file=sys.stderr)
        return 2

    if not ctx.config.allowed_chat_ids:
        log_event(logger, "allowlist_empty", hint="TELEGRAM_ALLOWED_CHAT_IDS khaali hai - koi reply nahi jaayega")

    state = BotState(ctx.supabase)
    try:
        offset = int(state.get(OFFSET_KEY, 0) or 0)
    except (TypeError, ValueError):
        offset = 0

    handled = 0
    while handled < MAX_UPDATES_PER_RUN:
        try:
            updates = fetch_updates(ctx, offset)
        except TelegramError as exc:
            message = str(exc)
            if "409" in message or "webhook" in message.lower():
                log_event(logger, "webhook_conflict", error=message)
                print(WEBHOOK_HINT, file=sys.stderr)
                return 3
            log_event(logger, "get_updates_failed", error=message)
            return 1

        if not updates:
            break

        for update in updates:
            try:
                update_id = int(update.get("update_id") or 0)
            except (TypeError, ValueError):
                continue
            row = normalise_update(update)
            if row is None:
                # Photo/voice/etc - kuch nahi karte, par offset aage badhao
                # warna ye update hamesha wapas aata rahega.
                offset = max(offset, update_id + 1)
                state.set(OFFSET_KEY, offset)
                continue

            status = process_update(ctx, row)
            log_event(
                logger,
                "update_handled",
                update_id=update_id,
                chat_id=row["chat_id"],
                kind=row["kind"],
                status=status,
            )
            if status not in OK_STATUSES:
                # Reply nahi gaya (ya model fail) - offset mat badhao, agla run
                # dobara koshish karega.
                return 1
            offset = max(offset, update_id + 1)
            state.set(OFFSET_KEY, offset)
            handled += 1
            if handled >= MAX_UPDATES_PER_RUN:
                break

    # Lambe kaam: har run ek step aage. Messages ke baad, taaki naya message
    # purane task ke peeche na atke.
    task_statuses = run_tasks(ctx, limit=1)
    log_event(logger, "poll_done", handled=handled, offset=offset, tasks=task_statuses)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent.jobs.poll", description="Telegram getUpdates poll karo")
    parser.add_argument("--check", action="store_true", help="sirf setup check karo, koi Telegram call nahi")
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.check:
        values = dict(os.environ)
        try:
            ctx = build_context(values)
        except (ConfigError, ModelError, SupabaseError) as exc:
            print(f"setup failed: {exc}", file=sys.stderr)
            return 2
        state = BotState(ctx.supabase)
        print(f"offset: {state.get(OFFSET_KEY, 0)}")
        print(f"allowlist: {ctx.config.allowed_chat_ids}")
        print("Setup theek hai. Ab `python -m agent.jobs.poll` chalao.")
        return 0

    return run()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

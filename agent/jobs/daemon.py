"""Continuous poller: ek hi job ghanton tak Telegram sunta hai.

Pehle har 5 minute pe ek chhota cron run hota tha, isliye jawab 5-15 minute me
aata tha. Ab job khud long-poll karta hai (`getUpdates` timeout 25s), isliye
message aane ke 2-5 second me jawab chala jaata hai.

GitHub ka job cap 6 ghante hai, isliye:

  * job khud ~5.5 ghante baad saaf-saaf exit karta hai (exit code 0),
  * `concurrency` group ek hi poller chalne deta hai, aur agla queued run
    turant shuru ho jaata hai,
  * cron (har 10 minute) sirf restart ke liye taiyar rehta hai.

State har handled message ke baad save hoti hai (`STATE_SAVE_CMD`), isliye job
beech me mare ya cancel ho to bhi jo jawab ja chuke hain unka record bacha
rehta hai - aur agla poller saved offset se shuru hota hai, isliye duplicate
jawab nahi jaate.

    python -m agent.jobs.daemon
"""

from __future__ import annotations

import argparse
import logging
import os
import shlex
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from ..config import ConfigError
from ..logs import annotate_error, annotate_warning, log_event, setup_logging
from ..models.base import ModelError
from ..state import state_label
from ..store import BotState
from ..supabase import SupabaseError
from ..telegram import TelegramError, normalise_update
from .turn import JobContext, build_context, process_update

OFFSET_KEY = "telegram_offset"
LONG_POLL_SECONDS = 25        # Telegram isi tak wait karta hai naye message ka
MAX_UPDATES_PER_CYCLE = 20    # ek baar me itne se zyada nahi (spam se bachne ke liye)
DEFAULT_BUDGET_MINUTES = 330  # job ka cap 350 - 20 minute ka margin
RETRY_SLEEP = 5.0             # network blip pe itna ruk ke dobara
SAVE_RETRIES = 2              # hook khud andar 3 baar try karta hai

WEBHOOK_HINT = (
    "Telegram getUpdates mana kar raha hai - bot pe webhook set hai. Hatao: "
    "curl -X POST 'https://api.telegram.org/bot<TOKEN>/deleteWebhook' (ya "
    "python -m agent.jobs.preflight --delete-webhook)"
)
TOKEN_HINT = (
    "Telegram ne TELEGRAM_BOT_TOKEN reject kar diya. @BotFather -> /mybots -> API Token "
    "se naya token lo, aur GitHub secret TELEGRAM_BOT_TOKEN update karo."
)

OK_STATUSES = {"ok", "duplicate", "blocked", "stranger", "model-error"}


@dataclass
class Settings:
    budget_minutes: float = DEFAULT_BUDGET_MINUTES
    long_poll_seconds: int = LONG_POLL_SECONDS
    max_updates: int = MAX_UPDATES_PER_CYCLE
    save_cmd: str = ""


def set_step_output(name: str, value: str) -> None:
    """GitHub step output - workflow isse aage ke steps ko rok sakta hai."""
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")
    except OSError:  # pragma: no cover - output optional hai
        pass


def update_date(update: Mapping[str, Any]) -> float | None:
    """Telegram ne message kab bheja (unix seconds) - latency naapne ke liye."""
    message = update.get("message")
    if not isinstance(message, Mapping):
        callback = update.get("callback_query")
        message = callback.get("message") if isinstance(callback, Mapping) else None
    if not isinstance(message, Mapping):
        return None
    try:
        value = float(message.get("date") or 0)
    except (TypeError, ValueError):
        return None
    return value or None


def run_save_hook(cmd: str, logger: logging.Logger, note: str = "") -> bool:
    """`STATE_SAVE_CMD` chalao (state ko branch pe push karta hai).

    `note` commit message me jaata hai (jaise "lag=3.2s upd=123"), isliye
    latency branch ke history me dikhti hai - message ka content nahi.
    """
    if not cmd.strip():
        return True
    env = dict(os.environ)
    if note:
        env["SAVE_NOTE"] = " ".join(str(note).split())[:80]
    for attempt in range(1, SAVE_RETRIES + 1):
        try:
            done = subprocess.run(
                shlex.split(cmd), capture_output=True, text=True, timeout=180, check=False, env=env
            )
        except (OSError, subprocess.SubprocessError) as exc:
            log_event(logger, "state_save_error", attempt=attempt, error=str(exc))
            continue
        tail = " ".join(((done.stdout or "") + " " + (done.stderr or "")).split())[-200:]
        log_event(
            logger, "state_save", attempt=attempt, ok=done.returncode == 0, tail=tail
        )
        if done.returncode == 0:
            return True
        if attempt < SAVE_RETRIES:
            time.sleep(2)
    # Save fail hone pe polling band nahi karte: bot ka jawab dena zyada
    # zaroori hai, aur job ke aakhir me ek aur save try hota hai.
    annotate_error(
        "state branch pe save fail ho raha hai - is run ka state khatre me hai.",
        title="state save failed",
    )
    return False


def _exit_on_stop(stop: threading.Event, finalize: Callable[[], None]) -> None:
    """SIGTERM/cancel: long poll ka intezaar kiye bina save karke niklo.

    Warna process blocked socket read me pada rehta hai aur GitHub usse hard
    kill kar deta hai - us case me purana poller zinda reh jaata hai aur naye
    poller ko 409 deta rehta hai.
    """
    stop.wait()
    finalize()
    logging.shutdown()
    os._exit(0)


def _install_signals(stop: threading.Event) -> None:
    def handler(_signum: int, _frame: Any) -> None:
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):  # pragma: no cover - main thread hi hota hai
            pass


def run(
    env: Mapping[str, str] | None = None,
    *,
    telegram: Any = None,
    settings: Settings | None = None,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
    stop: threading.Event | None = None,
) -> int:
    values = dict(os.environ if env is None else env)
    setup_logging(values.get("LOG_LEVEL", "INFO"), values.get("LOG_FORMAT", "json"))
    logger = logging.getLogger("agent.daemon")

    opts = settings or Settings(
        budget_minutes=float(values.get("DAEMON_BUDGET_MINUTES") or DEFAULT_BUDGET_MINUTES),
        long_poll_seconds=int(values.get("POLL_TIMEOUT") or LONG_POLL_SECONDS),
        save_cmd=str(values.get("STATE_SAVE_CMD") or ""),
    )
    _given_stop = stop
    stop = stop if stop is not None else threading.Event()
    _install_signals(stop)

    try:
        ctx = build_context(values, telegram=telegram)
    except (ConfigError, ModelError, SupabaseError) as exc:
        log_event(logger, "daemon_setup_failed", error=str(exc))
        annotate_error(str(exc), title="daemon setup failed")
        print(f"setup failed: {exc}", file=sys.stderr)
        return 2

    state = BotState(ctx.supabase)
    try:
        offset = int(state.get(OFFSET_KEY, 0) or 0)
    except (TypeError, ValueError):
        offset = 0

    saved = threading.Event()

    def finalize() -> None:
        if saved.is_set():
            return
        saved.set()
        run_save_hook(opts.save_cmd, logger)

    if stop is not _given_stop:
        # Production (koi stop event bahar se nahi diya): signal pe turant save
        # karke niklo, long poll ka intezaar nahi.
        threading.Thread(
            target=_exit_on_stop, args=(stop, finalize), daemon=True
        ).start()

    deadline = clock() + float(opts.budget_minutes) * 60
    handled_total = 0
    log_event(
        logger,
        "daemon_start",
        state=state_label(ctx.supabase),
        owners=sorted(ctx.effective_policy().owners),
        offset=offset,
        budget_minutes=opts.budget_minutes,
        long_poll=opts.long_poll_seconds,
        save_hook=bool(opts.save_cmd.strip()),
    )

    exit_code = 0
    while not stop.is_set():
        if clock() >= deadline:
            log_event(logger, "daemon_budget_done", handled=handled_total, offset=offset)
            break

        try:
            updates = ctx.telegram.get_updates(offset, timeout=opts.long_poll_seconds)
        except TelegramError as exc:
            message = str(exc)
            if "webhook" in message.lower():
                log_event(logger, "webhook_conflict", error=message)
                annotate_error(WEBHOOK_HINT, title="webhook conflict")
                exit_code = 3
                break
            if "409" in message:
                # Doosra poller pehle se chal raha hai (jaise purana run jo
                # cancel hone ke baad bhi zinda hai). Ye failure nahi hai -
                # wo poller kaam kar raha hai, hum chup-chaap hat jaate hain.
                log_event(logger, "another_poller", error=message)
                # Backup save band karo: wo purana poller state save kar raha
                # hai, hum apni purani copy se usse overwrite nahi karte.
                set_step_output("stand_down", "true")
                annotate_warning(
                    "Doosra poller pehle se chal raha hai (Telegram 409), isliye ye run "
                    "ruk gaya. Wo poller messages ka jawab de raha hai. Agar 5 minute se "
                    "zyada aisa ho to purana run cancel karo: Actions -> purana run -> Cancel."
                )
                exit_code = 0
                break
            if "401" in message or "Unauthorized" in message:
                log_event(logger, "token_rejected", error=message)
                annotate_error(TOKEN_HINT, title="token rejected")
                exit_code = 1
                break
            # Network blip / Telegram 5xx: marna nahi hai, thoda ruk ke dobara.
            log_event(logger, "get_updates_failed", error=message, retry_in=RETRY_SLEEP)
            sleep(RETRY_SLEEP)
            continue

        for update in list(updates or [])[: opts.max_updates]:
            if stop.is_set():
                break
            try:
                update_id = int(update.get("update_id") or 0)
            except (TypeError, ValueError):
                continue
            row = normalise_update(update)
            if row is None:
                # Photo/voice jo normalise nahi hua: offset aage badhao, warna
                # wahi update hamesha wapas aata rahega.
                offset = max(offset, update_id + 1)
                state.set(OFFSET_KEY, offset)
                continue

            arrived = update_date(update)
            status = process_update(ctx, row)
            lag = round(clock() - arrived, 1) if arrived else None
            log_event(
                logger,
                "update_handled",
                update_id=update_id,
                chat_id=row["chat_id"],
                kind=row["kind"],
                status=status,
                lag_seconds=lag,
            )
            if status not in OK_STATUSES:
                # Jawab nahi gaya: offset nahi badhate, agla cycle dobara koshish karega.
                continue
            offset = max(offset, update_id + 1)
            state.set(OFFSET_KEY, offset)
            handled_total += 1
            # Har message ke baad state branch pe save - job mare to bhi kuch na jaye.
            note = f"lag={lag}s upd={update_id}" if lag is not None else f"upd={update_id}"
            run_save_hook(opts.save_cmd, logger, note=note)

    # Normal stop (budget, cancel, SIGTERM): aakhri save.
    finalize()
    log_event(logger, "daemon_stop", handled=handled_total, offset=offset, exit_code=exit_code)
    return exit_code


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent.jobs.daemon", description="Continuous Telegram poller")
    parser.add_argument("--budget-minutes", type=float, default=None, help="itni der baad saaf exit")
    parser.add_argument("--check", action="store_true", help="sirf setup check, koi Telegram call nahi")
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
        print(f"owners: {sorted(ctx.effective_policy().owners)}")
        print(f"state: {state_label(ctx.supabase)}")
        print("Setup theek hai. Ab `python -m agent.jobs.daemon` chalao.")
        return 0

    settings = None
    if args.budget_minutes is not None:
        settings = Settings(budget_minutes=args.budget_minutes)
    return run(settings=settings)


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

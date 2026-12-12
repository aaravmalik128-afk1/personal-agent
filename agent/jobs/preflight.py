"""Preflight: run shuru hone se pehle saaf-saaf batao kya missing hai.

Actions ka cron chup-chaap fail hona sabse bura anubhav hai - "bot jawab nahi
de raha" aur log me kuch samajh nahi aata. Ye step har cheez check karta hai
aur GitHub ke log me `::error::` line daalta hai, jo run ke top pe laal dikhti
hai:

    python -m agent.jobs.preflight

Checks:
  1. TELEGRAM_BOT_TOKEN hai? Telegram ne use maana (getMe)?
  2. Koi webhook set nahi hai (warna getUpdates 409 deta hai)?
  3. Model key hai (MODEL_PROVIDER ke hisaab se)?
  4. State file likhi ja sakti hai?
  5. Owner kaun hai - secret se ya pehle message se bind hoga?

Koi bhi check fail ho to exit 1, aur baaki checks bhi chalte hain (ek hi run me
saari dikkatein pata chal jaayein).
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..config import Config, ConfigError
from ..logs import annotate_error, annotate_notice, setup_logging
from ..state import DEFAULT_STATE_FILE, JsonStateClient, open_state, state_label
from ..supabase import SupabaseError
from ..telegram import TelegramClient, TelegramError
from ..store import BotState

TOKEN_HELP = (
    "@BotFather -> /mybots -> apna bot -> API Token. Naya token lo, aur GitHub me "
    "Settings -> Secrets and variables -> Actions -> TELEGRAM_BOT_TOKEN me daalo."
)
MODEL_HELP = {
    "gemini": "GEMINI_API_KEY secret khaali hai. aistudio.google.com se free key lo "
              "(koi card nahi) aur GitHub secret GEMINI_API_KEY me daalo.",
    "openrouter": "OPENROUTER_API_KEY aur OPENROUTER_MODEL dono chahiye "
                  "(openrouter.ai se ':free' model id).",
    "nvidia": "NVIDIA_API_KEY secret khaali hai. build.nvidia.com/settings se free key lo "
              "aur GitHub secret NVIDIA_API_KEY me daalo.",
    "none": "Koi model key nahi mili. MODEL_PROVIDER=auto hai, isliye ek key chahiye: "
            "NVIDIA_API_KEY, GEMINI_API_KEY ya OPENROUTER_API_KEY.",
}


def mask(text: str, keep_start: int = 3, keep_end: int = 4) -> str:
    """Log me poora username na chale - public repo ke Actions log public hote hain."""
    text = str(text or "")
    if len(text) <= keep_start + keep_end:
        return "*" * len(text)
    return f"{text[:keep_start]}{'*' * (len(text) - keep_start - keep_end)}{text[-keep_end:]}"


def check_token(
    values: Mapping[str, str], problems: list[str], telegram_factory: Any = TelegramClient
) -> str | None:
    token = str(values.get("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        problems.append(f"TELEGRAM_BOT_TOKEN khaali hai. {TOKEN_HELP}")
        return None
    client = telegram_factory(token)
    try:
        me = client.get_me()
    except TelegramError as exc:
        detail = str(exc)
        if "401" in detail or "Unauthorized" in detail:
            problems.append(
                f"Telegram ne TELEGRAM_BOT_TOKEN reject kar diya ({detail}). {TOKEN_HELP}"
            )
        else:
            problems.append(f"Telegram tak nahi pahuncha (getMe: {detail}). Network ya token dekho.")
        return None
    username = str(me.get("username") or "")
    print(f"token ok - bot @{mask(username)} (id {me.get('id')})")
    try:
        info = client.get_webhook_info()
    except TelegramError as exc:
        problems.append(f"getWebhookInfo fail hua: {exc}")
        return username
    if str(info.get("url") or "").strip():
        problems.append(
            "Bot pe webhook set hai, isliye getUpdates 409 dega. Hatao: "
            f"curl -X POST 'https://api.telegram.org/bot<TOKEN>/deleteWebhook' (ya "
            f"python -m agent.jobs.preflight --delete-webhook)"
        )
    else:
        print("webhook: koi nahi (long polling chalega)")
    return username


def check_model(values: Mapping[str, str], problems: list[str]) -> str:
    try:
        config = Config.from_mapping(values)
    except ConfigError as exc:
        problems.append(str(exc))
        return ""
    provider = config.resolved_provider
    if not provider:
        problems.append(MODEL_HELP["none"])
        return ""
    model = {
        "gemini": config.gemini_model,
        "openrouter": config.openrouter_model,
        "nvidia": config.nvidia_model,
        "mock": "mock",
    }.get(provider, "")
    key = {
        "gemini": config.gemini_api_key,
        "openrouter": config.openrouter_api_key,
        "nvidia": config.nvidia_api_key,
        "mock": "offline",
    }.get(provider, "")
    if not key:
        problems.append(MODEL_HELP.get(provider, f"{provider} ki API key khaali hai."))
        return provider
    if provider == "openrouter" and not config.openrouter_model:
        problems.append(MODEL_HELP["openrouter"])
        return provider
    source = " (MODEL_PROVIDER=auto se chuna)" if config.model_provider == "auto" else ""
    print(f"model: {provider} {model}{source}")
    return provider


def check_state(values: Mapping[str, str], problems: list[str]) -> None:
    try:
        client = open_state(values)
    except SupabaseError as exc:
        problems.append(f"state backend ban nahi raha: {exc}")
        return
    label = state_label(client)
    if isinstance(client, JsonStateClient):
        path = client.path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            handle, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".preflight-")
            os.close(handle)
            os.unlink(tmp)
        except OSError as exc:
            problems.append(f"state file {path} likhi nahi ja sakti: {exc}")
            return
        rows = client.select("conversations", {"select": "chat_id", "limit": "1000"})
        print(f"state: {label} ({len(rows)} chat{'s' if len(rows) != 1 else ''} saved)")
    else:
        print(f"state: {label}")


def check_owner(values: Mapping[str, str], problems: list[str]) -> None:
    configured = str(values.get("TELEGRAM_ALLOWED_CHAT_IDS") or "").strip()
    if configured:
        print(f"owner: secret se set ({configured})")
        return
    try:
        client = open_state(values)
        owner = BotState(client).get("owner_chat_id")
    except SupabaseError as exc:
        problems.append(f"owner state padhi nahi ja saki: {exc}")
        return
    if owner:
        print(f"owner: state me bound (chat {owner})")
        return
    if str(values.get("OWNER_AUTOBIND") or "true").strip().lower() in {"0", "false", "no", "off"}:
        problems.append(
            "Koi owner set nahi hai aur OWNER_AUTOBIND=false hai - bot kisi ko jawab nahi dega. "
            "TELEGRAM_ALLOWED_CHAT_IDS secret me apna chat id daalo."
        )
        return
    annotate_notice(
        "Koi owner set nahi hai: bot pe pehla message karne wala hi owner ban jaayega "
        "(chat id state me save hogi, phir kabhi nahi badlegi)."
    )


def run(env: Mapping[str, str] | None = None, telegram_factory: Any = TelegramClient) -> int:
    values = dict(os.environ if env is None else env)
    setup_logging(values.get("LOG_LEVEL", "INFO"), values.get("LOG_FORMAT", "text"))
    problems: list[str] = []
    check_token(values, problems, telegram_factory)
    check_model(values, problems)
    check_state(values, problems)
    check_owner(values, problems)

    if problems:
        for problem in problems:
            annotate_error(problem, title="personal-agent setup")
            print(f"PROBLEM: {problem}", file=sys.stderr)
        print(
            f"\n{len(problems)} problem(s) - run rok diya. Upar wali line padho, "
            "phir Actions -> agent-turn -> Run workflow se dobara chalao.",
            file=sys.stderr,
        )
        return 1
    print("preflight ok")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agent.jobs.preflight", description="Setup check")
    parser.add_argument("--delete-webhook", action="store_true", help="webhook hata do (getUpdates ke liye)")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.delete_webhook:
        token = str(os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
        if not token:
            annotate_error("TELEGRAM_BOT_TOKEN khaali hai - webhook delete nahi ho sakta.", "preflight")
            return 2
        try:
            TelegramClient(token, timeout=20).delete_webhook()
        except TelegramError as exc:
            annotate_error(f"deleteWebhook fail hua: {exc}", "preflight")
            return 2
        print("webhook hata diya")
    try:
        return run()
    except ConfigError as exc:  # pragma: no cover - config path
        annotate_error(str(exc), "config")
        return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

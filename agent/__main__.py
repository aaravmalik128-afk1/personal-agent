"""Entry point: `personal-agent` ya `python -m agent`."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from .bot import Bot
from .config import Config, ConfigError
from .logs import log_event, setup_logging
from .memory import MemoryStore
from .policy import build_policy
from .recall import Document, Recaller
from .models import build_provider
from .models.base import ModelError
from .runtime import AgentRuntime, load_system_prompt
from .telegram import TelegramClient, TelegramError
from .tools import build_default_registry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="personal-agent",
        description="Chhota self-hosted personal agent jo Telegram pe baat karta hai.",
    )
    parser.add_argument("--env-file", default=".env", help="env file ka path (default: .env)")
    parser.add_argument(
        "--check",
        action="store_true",
        help="config aur imports check karo, phir exit (koi network call nahi)",
    )
    parser.add_argument("--once", metavar="TEXT", help="ek message process karo aur exit (debugging)")
    parser.add_argument("--log-level", default=None, help="DEBUG | INFO | WARNING | ERROR")
    parser.add_argument("--log-format", default=None, help="json | text")
    return parser


def build_runtime(config: Config, provider=None) -> AgentRuntime:
    """Config se poora runtime banao (tests bhi isi ko use karte hain)."""
    memory = MemoryStore(config.memory_file)
    # v1 me history process ke andar hai (file me nahi), isliye recall sirf notes
    # pe chalta hai - current chat ki baat model ko prompt me pehle se milti hai.
    recaller = Recaller(
        notes_provider=lambda: [
            Document(kind="note", text=entry.text, ts=entry.ts) for entry in memory.entries()
        ]
    )
    registry = build_default_registry(
        workspace=config.workspace_dir,
        memory=memory,
        extra_confirm=config.extra_confirm_tools,
        recaller=recaller,
    )
    provider = provider or build_provider(config)
    policy = build_policy(
        owners=config.allowed_chat_ids,
        trusted=config.trusted_chat_ids,
        trusted_tools=config.trusted_tools or None,
    )
    system_prompt = load_system_prompt(config.system_prompt_file)
    return AgentRuntime(
        provider=provider,
        registry=registry,
        memory=memory,
        system_prompt=system_prompt,
        max_steps=config.max_steps,
        history_limit=config.history_limit,
        memory_in_prompt=config.memory_in_prompt,
        policy=policy,
    )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        config = Config.load(args.env_file)
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        return 2

    if args.log_level:
        config.log_level = args.log_level.upper()
    if args.log_format:
        config.log_format = args.log_format.lower()
    setup_logging(config.log_level, config.log_format)
    logger = logging.getLogger("agent")

    try:
        config.validate(require_telegram=not args.check)
        config.prepare()
    except ConfigError as exc:
        print(f"Config error: {exc}", file=sys.stderr)
        log_event(logger, "config_error", error=str(exc))
        return 2

    try:
        runtime = build_runtime(config)
    except ModelError as exc:
        print(f"Model setup error: {exc}", file=sys.stderr)
        log_event(logger, "model_setup_failed", error=str(exc))
        return 2

    if args.check:
        info = config.summary()
        info["tools"] = runtime.registry.names()
        info["confirm_required"] = [
            name for name in runtime.registry.names() if runtime.registry.requires_confirmation(name)
        ]
        print(json.dumps(info, indent=2, ensure_ascii=False))
        print("\nConfig theek lag raha hai. Ab `personal-agent` chalao.")
        return 0

    if args.once:
        reply = runtime.handle_user_message(0, args.once)
        print(reply.text)
        if reply.pending is not None:
            print("\n(pending confirmation - interactive mode me Telegram pe poochha jaata)")
        return 0

    try:
        telegram = TelegramClient(config.telegram_bot_token, timeout=config.poll_timeout + 20)
    except TelegramError as exc:
        print(f"Telegram setup error: {exc}", file=sys.stderr)
        return 2

    bot = Bot(config=config, runtime=runtime, telegram=telegram)
    if not config.allowed_chat_ids:
        log_event(
            logger,
            "allowlist_empty",
            hint="Bot kisi ko kaam nahi dega. Telegram pe message karke apna chat id lo, .env me daalo.",
        )
    try:
        bot.run_forever()
    except KeyboardInterrupt:
        log_event(logger, "bot_stopped", reason="keyboard_interrupt")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

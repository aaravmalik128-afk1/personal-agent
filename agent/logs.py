"""Structured logging: ek line = ek JSON object.

Use:
    from agent.logs import log_event, setup_logging
    setup_logging(level="INFO", fmt="json")
    log_event(logger, "tool_call", tool="web_fetch", ok=True)

Secret-wali keys (token, key, secret, password) automatically "***" ho jaati
hain, taaki log me kabhi API key na chali jaaye.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

SECRET_HINTS = ("token", "key", "secret", "password", "passwd", "authorization")
REDACTED = "***"


def redact(fields: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for key, value in fields.items():
        if any(hint in str(key).lower() for hint in SECRET_HINTS):
            clean[key] = REDACTED
        elif isinstance(value, (str, int, float, bool)) or value is None:
            clean[key] = value
        else:
            clean[key] = str(value)
    return clean


class JsonFormatter(logging.Formatter):
    """Har record ko ek JSON line bana deta hai."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "event": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if fields:
            payload.update(redact(dict(fields)))
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        stamp = datetime.fromtimestamp(record.created, tz=timezone.utc).strftime("%H:%M:%S")
        line = f"{stamp} {record.levelname:<7} {record.getMessage()}"
        fields = getattr(record, "fields", None)
        if fields:
            extras = " ".join(f"{k}={v}" for k, v in redact(dict(fields)).items())
            if extras:
                line = f"{line} {extras}"
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


def setup_logging(level: str = "INFO", fmt: str = "json", stream=None) -> None:
    handler = logging.StreamHandler(stream or sys.stdout)
    handler.setFormatter(JsonFormatter() if fmt.lower() == "json" else TextFormatter())
    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    # Third-party libraries ko shant rakho.
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields: Any) -> None:
    """Ek structured event likho."""
    logger.log(level, event, extra={"fields": fields})


def annotate_error(message: str, title: str = "agent setup") -> None:
    """GitHub Actions ke log me laal error line (run ke top pe dikhti hai).

    Actions annotation ek hi line ka hota hai, isliye newline flatten karte hain.
    """
    flat = " ".join(str(message).split())
    print(f"::error title={title}::{flat}", file=sys.stderr)


def annotate_warning(message: str) -> None:
    flat = " ".join(str(message).split())
    print(f"::warning::{flat}", file=sys.stderr)


def annotate_notice(message: str) -> None:
    flat = " ".join(str(message).split())
    print(f"::notice::{flat}", file=sys.stderr)

"""Dispatcher: Telegram webhook leta hai aur ek GitHub Actions run trigger karta hai.

Ye service jaan-boojh kar bewakoof hai. Yahan koi model call nahi, koi history
nahi, koi tool nahi. Iska kaam bas:

    Telegram  --webhook-->  [ye service]  --repository_dispatch-->  GitHub Actions
                                |
                                +--> Supabase `inbox` me message likh do (anon key,
                                     sirf INSERT allowed - dekho db/schema.sql)

Message ka text GitHub ke paas nahi jaata. Public repo me workflow payload
padha ja sakta hai, isliye payload me sirf chat_id aur update_id jaate hain.

Chalao:
    python -m dispatcher.main
    python -m dispatcher.main --check     # sirf config check
"""

from __future__ import annotations

import argparse
import hmac
import json
import logging
import os
import sys
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Mapping

from agent.logs import log_event, setup_logging
from agent.supabase import SupabaseClient, SupabaseError
from agent.telegram import normalise_update

INBOX_TABLE = "inbox"
MAX_BODY_BYTES = 64 * 1024
DEFAULT_EVENT_TYPE = "agent-turn"


class DispatcherError(RuntimeError):
    """Dispatcher ke andar ki samajh me aane wali galti."""


# --------------------------------------------------------------------- config
@dataclass
class DispatcherConfig:
    telegram_webhook_secret: str
    github_token: str
    github_repo: str
    supabase_url: str
    supabase_anon_key: str
    event_type: str = DEFAULT_EVENT_TYPE
    host: str = "0.0.0.0"
    port: int = 8080

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "DispatcherConfig":
        values = dict(os.environ if env is None else env)
        return cls(
            telegram_webhook_secret=values.get("TELEGRAM_WEBHOOK_SECRET", "").strip(),
            github_token=values.get("GITHUB_TOKEN", "").strip(),
            github_repo=values.get("GITHUB_REPO", "").strip(),
            supabase_url=values.get("SUPABASE_URL", "").strip(),
            supabase_anon_key=values.get("SUPABASE_ANON_KEY", "").strip(),
            event_type=values.get("WORKFLOW_EVENT_TYPE", DEFAULT_EVENT_TYPE).strip() or DEFAULT_EVENT_TYPE,
            host=values.get("DISPATCHER_HOST", "0.0.0.0").strip() or "0.0.0.0",
            port=int(values.get("DISPATCHER_PORT") or 8080),
        )

    def validate(self) -> None:
        missing = [
            name
            for name, value in (
                ("TELEGRAM_WEBHOOK_SECRET", self.telegram_webhook_secret),
                ("GITHUB_TOKEN", self.github_token),
                ("GITHUB_REPO", self.github_repo),
                ("SUPABASE_URL", self.supabase_url),
                ("SUPABASE_ANON_KEY", self.supabase_anon_key),
            )
            if not value
        ]
        if missing:
            raise DispatcherError("Ye env khaali hain: " + ", ".join(missing))
        if "/" not in self.github_repo:
            raise DispatcherError("GITHUB_REPO 'owner/repo' format me hona chahiye")
        if len(self.telegram_webhook_secret) < 16:
            raise DispatcherError("TELEGRAM_WEBHOOK_SECRET kam se kam 16 chars rakho")

    def summary(self) -> dict[str, Any]:
        return {
            "github_repo": self.github_repo,
            "event_type": self.event_type,
            "listen": f"{self.host}:{self.port}",
            "webhook_path": "/telegram/webhook",
        }


# -------------------------------------------------------------------- github
class GithubDispatcher:
    """Sirf ek kaam: repository_dispatch fire karna.

    Token fine-grained hona chahiye: sirf is repo pe Actions read/write, aur
    kuch nahi. Iske paas code push karne ka haq bhi nahi chahiye.
    """

    def __init__(self, token: str, repo: str, event_type: str = DEFAULT_EVENT_TYPE, timeout: float = 8.0):
        self.token = token
        self.repo = repo
        self.event_type = event_type
        self.timeout = timeout

    def dispatch(self, chat_id: int, update_id: int) -> dict[str, Any]:
        import urllib.error
        import urllib.request

        url = f"https://api.github.com/repos/{self.repo}/dispatches"
        body = json.dumps(
            {
                "event_type": self.event_type,
                # Sirf routing info - message ka text kabhi yahan nahi aata.
                "client_payload": {"chat_id": int(chat_id), "update_id": int(update_id)},
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "Content-Type": "application/json",
                "User-Agent": "personal-agent-dispatcher/0.2",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return {"status": response.status}
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")[:300]
            except Exception:  # noqa: BLE001
                pass
            raise DispatcherError(f"GitHub dispatch failed: HTTP {exc.code} {detail}") from None
        except urllib.error.URLError as exc:
            raise DispatcherError(f"GitHub tak nahi pahuncha: {exc.reason}") from None
        except (TimeoutError, OSError) as exc:
            raise DispatcherError(f"GitHub dispatch timeout: {exc}") from None


# ---------------------------------------------------------------- update->row
def extract_update(update: Mapping[str, Any]) -> dict[str, Any] | None:
    """Telegram update se sirf wahi nikaalo jo worker ko chahiye.

    Logic `agent.telegram.normalise_update` me hai - polling path wahi use
    karta hai, taaki dono jagah ek hi behaviour rahe.
    """
    return normalise_update(update)


# ----------------------------------------------------------------- dispatcher
class Dispatcher:
    def __init__(
        self,
        config: DispatcherConfig,
        supabase: Any = None,
        github: Any = None,
        logger: logging.Logger | None = None,
    ):
        self.config = config
        self.supabase = supabase or SupabaseClient(config.supabase_url, config.supabase_anon_key)
        self.github = github or GithubDispatcher(
            config.github_token, config.github_repo, config.event_type
        )
        self.logger = logger or logging.getLogger("agent.dispatcher")

    # ------------------------------------------------------------- webhook
    def handle_webhook(self, headers: Mapping[str, str], body: bytes) -> tuple[int, dict[str, Any]]:
        lowered = {str(k).lower(): v for k, v in headers.items()}
        provided = str(lowered.get("x-telegram-bot-api-secret-token") or "")
        if not hmac.compare_digest(provided, self.config.telegram_webhook_secret):
            log_event(self.logger, "bad_secret", level=logging.WARNING)
            return 401, {"ok": False, "error": "bad secret token"}

        if len(body) > MAX_BODY_BYTES:
            return 413, {"ok": False, "error": "body too large"}

        try:
            update = json.loads(body.decode("utf-8", "replace") or "{}")
        except json.JSONDecodeError:
            return 400, {"ok": False, "error": "bad json"}
        if not isinstance(update, dict):
            return 400, {"ok": False, "error": "bad update"}

        row = extract_update(update)
        if row is None:
            log_event(self.logger, "update_ignored", keys=sorted(update))
            return 200, {"ok": True, "ignored": True}

        # 1. Message Supabase inbox me (anon key: insert only).
        try:
            self.supabase.insert(INBOX_TABLE, row, on_conflict="update_id", ignore_duplicates=True)
        except SupabaseError as exc:
            log_event(self.logger, "inbox_insert_failed", error=str(exc))
            # Telegram ko 5xx do - wo retry karega, aur update_id duplicate hai
            # isliye double row nahi banegi.
            return 502, {"ok": False, "error": "inbox write failed"}

        # 2. Worker ko jagao.
        try:
            self.github.dispatch(row["chat_id"], row["update_id"])
        except DispatcherError as exc:
            log_event(self.logger, "dispatch_failed", error=str(exc), update_id=row["update_id"])
            # Row inbox me padi hai; scheduled drain use utha lega. Telegram se
            # retry bhi karwa lete hain (duplicate update_id safe hai).
            return 502, {"ok": False, "error": "dispatch failed"}

        log_event(
            self.logger,
            "dispatched",
            chat_id=row["chat_id"],
            update_id=row["update_id"],
            kind=row["kind"],
        )
        return 200, {"ok": True}


# ---------------------------------------------------------------------- http
def make_handler(dispatcher: Dispatcher, logger: logging.Logger):
    class Handler(BaseHTTPRequestHandler):
        server_version = "personal-agent-dispatcher/0.2"

        def do_GET(self) -> None:  # noqa: N802 - stdlib ka naam
            if self.path.split("?")[0] == "/health":
                self._respond(200, {"ok": True, "service": "personal-agent-dispatcher"})
            else:
                self._respond(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path.split("?")[0] != "/telegram/webhook":
                self._respond(404, {"ok": False, "error": "not found"})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self._respond(400, {"ok": False, "error": "bad content-length"})
                return
            if length > MAX_BODY_BYTES:
                self._respond(413, {"ok": False, "error": "body too large"})
                return
            body = self.rfile.read(length) if length else b""
            try:
                status, payload = dispatcher.handle_webhook(dict(self.headers.items()), body)
            except Exception as exc:  # noqa: BLE001 - server kabhi na mare
                log_event(logger, "handler_crashed", error=f"{type(exc).__name__}: {exc}")
                status, payload = 500, {"ok": False, "error": "internal error"}
            self._respond(status, payload)

        def _respond(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, fmt: str, *args: Any) -> None:
            log_event(logger, "http", line=fmt % args)

    return Handler


def serve(config: DispatcherConfig, dispatcher: Dispatcher, logger: logging.Logger) -> None:
    server = ThreadingHTTPServer((config.host, config.port), make_handler(dispatcher, logger))
    log_event(logger, "dispatcher_started", **config.summary())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log_event(logger, "dispatcher_stopped")
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="dispatcher", description="Telegram webhook -> GitHub Actions")
    parser.add_argument("--check", action="store_true", help="config check karo, phir exit")
    args = parser.parse_args(argv)

    setup_logging(os.environ.get("LOG_LEVEL", "INFO"), os.environ.get("LOG_FORMAT", "json"))
    logger = logging.getLogger("agent.dispatcher")

    try:
        config = DispatcherConfig.from_env()
        config.validate()
    except DispatcherError as exc:
        print(f"dispatcher config error: {exc}", file=sys.stderr)
        log_event(logger, "config_error", error=str(exc))
        return 2

    if args.check:
        print(json.dumps(config.summary(), indent=2, ensure_ascii=False))
        print("Config theek hai. Ab `python -m dispatcher.main` chalao.")
        return 0

    dispatcher = Dispatcher(config, logger=logger)
    serve(config, dispatcher, logger)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

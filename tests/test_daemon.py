"""Continuous poller tests: loop, budget, save hook, graceful stop.

Sab in-memory: fake Telegram, fake clock, mock model. Koi network nahi.
"""

from __future__ import annotations

import io
import json
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from agent.jobs import daemon
from agent.jobs import turn as job
from agent.models.base import ModelReply
from agent.state import JsonStateClient
from agent.store import BotState
from agent.telegram import TelegramError
from tests.helpers import FakeTelegram

CHAT = 555001


class FakeClock:
    def __init__(self, start: float = 1_000_000.0):
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class FakeDaemonTelegram(FakeTelegram):
    """getUpdates har call pe clock aage badhata hai (long poll jaisa)."""

    def __init__(self, batches=None, errors=None, clock=None, poll_seconds=25.0):
        super().__init__()
        self.batches = list(batches or [])
        self.errors = list(errors or [])
        self.clock = clock
        self.poll_seconds = poll_seconds
        self.calls = 0
        self.offsets: list[int] = []

    def get_updates(self, offset: int = 0, timeout: int = 0):
        self.calls += 1
        self.offsets.append(offset)
        if self.errors:
            raise TelegramError(self.errors.pop(0))
        if self.batches:
            # Message turant mila - long poll ne wait nahi kiya.
            return self.batches.pop(0)
        if self.clock is not None:
            self.clock.advance(self.poll_seconds)
        return []


def text_update(update_id: int, text: str = "hello", chat_id: int = CHAT, date: float | None = None) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": int(time.time() if date is None else date),
            "text": text,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id},
        },
    }


class DaemonTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state_file = self.root / "state" / "state.json"

    def env(self) -> dict[str, str]:
        return {
            "MODEL_PROVIDER": "mock",
            "TELEGRAM_BOT_TOKEN": "test-token",
            "TELEGRAM_ALLOWED_CHAT_IDS": str(CHAT),
            "WORKSPACE_DIR": str(self.root / "workspace"),
            "STATE_FILE": str(self.state_file),
            "LOG_LEVEL": "CRITICAL",
            "LOG_FORMAT": "text",
        }

    def make_ctx(self, telegram):
        return job.build_context(self.env(), telegram=telegram)

    def run_daemon(self, ctx, telegram, *, budget=0.05, save_cmd="", clock=None, stop=None):
        clock = clock or FakeClock()
        settings = daemon.Settings(budget_minutes=budget, long_poll_seconds=25, save_cmd=save_cmd)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(job, "build_context", return_value=ctx), \
             mock.patch.object(daemon, "build_context", return_value=ctx), \
             redirect_stdout(out), redirect_stderr(err):
            code = daemon.run(
                self.env(), telegram=telegram, settings=settings,
                clock=clock, sleep=lambda s: clock.advance(s), stop=stop,
            )
        return code, out.getvalue(), err.getvalue()

    # ------------------------------------------------------------------ loop
    def test_message_handled_and_offset_saved(self) -> None:
        clock = FakeClock()
        telegram = FakeDaemonTelegram([[text_update(100, "bhai kya haal")]], clock=clock)
        ctx = self.make_ctx(telegram)

        code, _out, err = self.run_daemon(ctx, telegram, budget=0.05, clock=clock)

        self.assertEqual(code, 0, err)
        self.assertEqual(telegram.last_text, ctx.runtime.provider.default_text)
        self.assertEqual(BotState(ctx.supabase).get("telegram_offset"), 101)

    def test_budget_exit_is_clean_and_stops_polling(self) -> None:
        clock = FakeClock()
        telegram = FakeDaemonTelegram([], clock=clock)
        ctx = self.make_ctx(telegram)

        code, _out, err = self.run_daemon(ctx, telegram, budget=0.05, clock=clock)

        self.assertEqual(code, 0, err)
        # 3 second budget, har poll 25s - ek do call me khatam.
        self.assertLessEqual(telegram.calls, 3)

    def test_save_hook_runs_after_each_handled_message(self) -> None:
        clock = FakeClock()
        telegram = FakeDaemonTelegram(
            [[text_update(1, "ek"), text_update(2, "do")]], clock=clock
        )
        ctx = self.make_ctx(telegram)

        with mock.patch.object(daemon.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="state: saved", stderr="")
            code, _out, _err = self.run_daemon(ctx, telegram, budget=0.05, save_cmd="bash save.sh", clock=clock)

        self.assertEqual(code, 0)
        # do messages + aakhri stop save
        self.assertEqual(run.call_count, 3)
        self.assertEqual(len(ctx.telegram.sent), 2)

    def test_save_hook_gets_latency_note(self) -> None:
        clock = FakeClock()
        arrived = clock.now - 3.0
        telegram = FakeDaemonTelegram([[text_update(9, "hi", date=arrived)]], clock=clock)
        ctx = self.make_ctx(telegram)

        with mock.patch.object(daemon.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            self.run_daemon(ctx, telegram, budget=0.05, save_cmd="bash save.sh", clock=clock)

        note = run.call_args_list[0].kwargs["env"]["SAVE_NOTE"]
        self.assertIn("lag=3.0s", note)
        self.assertIn("upd=9", note)

    def test_save_hook_failure_does_not_stop_polling(self) -> None:
        clock = FakeClock()
        telegram = FakeDaemonTelegram(
            [[text_update(1, "ek")], [text_update(2, "do")]], clock=clock
        )
        ctx = self.make_ctx(telegram)

        with mock.patch.object(daemon.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=1, stdout="", stderr="push failed")
            code, _out, err = self.run_daemon(ctx, telegram, budget=0.05, save_cmd="bash save.sh", clock=clock)

        self.assertEqual(code, 0)
        self.assertEqual(len(ctx.telegram.sent), 2, "save fail hone pe bhi jawab jaate hain")
        self.assertIn("::error", err)

    def test_stop_event_exits_gracefully_with_final_save(self) -> None:
        clock = FakeClock()
        telegram = FakeDaemonTelegram([], clock=clock)
        ctx = self.make_ctx(telegram)
        stop = threading.Event()
        stop.set()  # SIGTERM jaisa: pehle hi set

        with mock.patch.object(daemon.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            code, _out, _err = self.run_daemon(
                ctx, telegram, budget=10, save_cmd="bash save.sh", clock=clock, stop=stop
            )

        self.assertEqual(code, 0, "cancel/SIGTERM pe run fail nahi hota")
        self.assertEqual(telegram.calls, 0)
        self.assertEqual(run.call_count, 1, "nikalte waqt ek aakhri save")

    def test_duplicate_update_does_not_double_reply(self) -> None:
        clock = FakeClock()
        telegram = FakeDaemonTelegram(
            [[text_update(100, "ek")], [text_update(100, "ek")]], clock=clock
        )
        ctx = self.make_ctx(telegram)

        code, _out, _err = self.run_daemon(ctx, telegram, budget=0.05, clock=clock)

        self.assertEqual(code, 0)
        self.assertEqual(len(ctx.telegram.sent), 1)

    # ---------------------------------------------------------------- errors
    def test_webhook_conflict_is_loud_and_exits(self) -> None:
        clock = FakeClock()
        telegram = FakeDaemonTelegram(
            errors=[
                "getUpdates: HTTP 409 {\"ok\":false,\"error_code\":409,"
                "\"description\":\"Conflict: can't use getUpdates method while webhook is active\"}"
            ],
            clock=clock,
        )
        ctx = self.make_ctx(telegram)

        code, _out, err = self.run_daemon(ctx, telegram, budget=10, clock=clock)

        self.assertEqual(code, 3)
        self.assertIn("::error", err)
        self.assertIn("webhook", err.lower())

    def test_second_poller_stands_down_instead_of_failing(self) -> None:
        # "terminated by other getUpdates request" = doosra poller chal raha
        # hai. Wo jawab de raha hai, isliye ye run fail nahi hota.
        clock = FakeClock()
        telegram = FakeDaemonTelegram(
            errors=[
                "getUpdates: HTTP 409 {\"ok\":false,\"error_code\":409,"
                "\"description\":\"Conflict: terminated by other getUpdates request; "
                "make sure that only one bot instance is running\"}"
            ],
            clock=clock,
        )
        ctx = self.make_ctx(telegram)

        out_file = self.root / "gh_output"
        out_file.write_text("", encoding="utf-8")
        with mock.patch.dict("os.environ", {"GITHUB_OUTPUT": str(out_file)}):
            code, _out, err = self.run_daemon(ctx, telegram, budget=10, clock=clock)

        self.assertIn("stand_down=true", out_file.read_text(encoding="utf-8"))
        self.assertEqual(code, 0, "duplicate poller pe run laal nahi hota")
        self.assertIn("::warning", err)
        self.assertNotIn("::error", err)
        self.assertIn("Doosra poller", err)

    def test_rejected_token_is_loud_and_exits(self) -> None:
        clock = FakeClock()
        telegram = FakeDaemonTelegram(errors=["getUpdates: HTTP 401 Unauthorized"], clock=clock)
        ctx = self.make_ctx(telegram)

        code, _out, err = self.run_daemon(ctx, telegram, budget=10, clock=clock)

        self.assertEqual(code, 1)
        self.assertIn("::error", err)
        self.assertIn("TELEGRAM_BOT_TOKEN", err)

    def test_network_blip_is_retried_not_fatal(self) -> None:
        clock = FakeClock()
        telegram = FakeDaemonTelegram(
            [[text_update(5, "late but fine")]],
            errors=["getUpdates: network error: down"],
            clock=clock,
        )
        ctx = self.make_ctx(telegram)

        code, _out, err = self.run_daemon(ctx, telegram, budget=0.2, clock=clock)

        self.assertEqual(code, 0, err)
        self.assertEqual(telegram.last_text, ctx.runtime.provider.default_text)
        self.assertNotIn("::error", err)

    # --------------------------------------------------------------- latency
    def test_lag_is_logged_for_each_message(self) -> None:
        clock = FakeClock()
        arrived = clock.now - 2.0  # 2 second pehle bheja gaya
        telegram = FakeDaemonTelegram([[text_update(7, "hi", date=arrived)]], clock=clock)
        ctx = self.make_ctx(telegram)
        env = dict(self.env())
        env["LOG_FORMAT"] = "json"
        env["LOG_LEVEL"] = "INFO"

        buf = io.StringIO()
        settings = daemon.Settings(budget_minutes=0.05, long_poll_seconds=25, save_cmd="")
        with mock.patch.object(job, "build_context", return_value=ctx), \
             mock.patch.object(daemon, "build_context", return_value=ctx), \
             redirect_stdout(buf), redirect_stderr(io.StringIO()):
            daemon.run(env, telegram=telegram, settings=settings,
                       clock=clock, sleep=lambda s: clock.advance(s))

        handled = [line for line in buf.getvalue().splitlines() if "update_handled" in line]
        self.assertTrue(handled, buf.getvalue())
        row = json.loads(handled[0])
        self.assertEqual(row["lag_seconds"], 2.0)


if __name__ == "__main__":
    unittest.main()

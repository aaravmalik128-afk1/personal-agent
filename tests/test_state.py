"""State store tests: JSON file jo runs ke beech bachti hai.

Sab kuch local - koi network, koi API key nahi.
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from agent.config import Config
from agent.jobs import poll as poll_job
from agent.jobs import preflight
from agent.jobs import turn as job
from agent.models.base import ModelReply
from agent.state import JsonStateClient, open_state, state_label
from agent.store import BotState, ConversationStore, SupabaseMemory, TaskStore
from agent.supabase import SupabaseError
from agent.telegram import TelegramError
from tests.helpers import FakeTelegram

CHAT = 555001
OTHER = 999888


class FakePollTelegram(FakeTelegram):
    def __init__(self, batches=None, error: str | None = None):
        super().__init__()
        self.batches = list(batches or [])
        self.error = error
        self.offsets: list[int] = []

    def get_updates(self, offset: int = 0, timeout: int = 0):
        self.offsets.append(offset)
        if self.error:
            raise TelegramError(self.error)
        return self.batches.pop(0) if self.batches else []


def text_update(update_id: int, text: str = "hello", chat_id: int = CHAT) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 0,
            "text": text,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id},
        },
    }


class JsonStateClientTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "state" / "state.json"

    def test_fresh_state_is_empty_and_not_on_disk_yet(self) -> None:
        client = JsonStateClient(self.path)
        self.assertEqual(client.select("conversations"), [])
        self.assertFalse(self.path.exists())

    def test_insert_persists_across_instances(self) -> None:
        client = JsonStateClient(self.path)
        written = client.insert("memory_entries", {"text": "pehli baat", "tags": ["x"]})
        self.assertEqual(written[0]["id"], 1)
        self.assertTrue(self.path.exists())

        again = JsonStateClient(self.path)
        rows = again.select("memory_entries", {"select": "*", "limit": "10"})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "pehli baat")
        self.assertEqual(rows[0]["tags"], ["x"])
        self.assertTrue(rows[0]["created_at"])

    def test_filters_order_and_limit(self) -> None:
        client = JsonStateClient(self.path)
        client.insert("memory_entries", {"text": "a"})
        client.insert("memory_entries", {"text": "b"})
        client.insert("conversations", {"chat_id": CHAT, "messages": [], "last_update_id": 0})

        self.assertEqual(len(client.select("memory_entries", {"limit": "1"})), 1)
        newest = client.select("memory_entries", {"order": "id.desc", "limit": "1"})
        self.assertEqual(newest[0]["text"], "b")
        self.assertEqual(len(client.select("conversations", {"chat_id": f"eq.{CHAT}"})), 1)
        self.assertEqual(client.select("conversations", {"chat_id": "eq.404"}), [])

    def test_upsert_on_conflict_updates_same_row(self) -> None:
        client = JsonStateClient(self.path)
        client.insert("bot_state", {"key": "telegram_offset", "value": 5}, on_conflict="key")
        client.insert("bot_state", {"key": "telegram_offset", "value": 9}, on_conflict="key")
        rows = client.select("bot_state", {"key": "eq.telegram_offset"})
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["value"], 9)

    def test_boolean_filter_and_update(self) -> None:
        client = JsonStateClient(self.path)
        client.insert("inbox", {"update_id": 1, "chat_id": CHAT, "text": "hi"})
        pending = client.select("inbox", {"processed": "eq.false", "limit": "5"})
        self.assertEqual(len(pending), 1)
        touched = client.update("inbox", {"id": f"eq.{pending[0]['id']}", "processed": "eq.false"},
                                {"processed": True})
        self.assertEqual(len(touched), 1)
        self.assertEqual(client.select("inbox", {"processed": "eq.false"}), [])

    def test_delete(self) -> None:
        client = JsonStateClient(self.path)
        row = client.insert("inbox", {"update_id": 7, "chat_id": CHAT})[0]
        client.delete("inbox", {"id": f"eq.{row['id']}"})
        self.assertEqual(client.select("inbox"), [])

    def test_corrupt_file_raises_instead_of_resetting(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(SupabaseError):
            JsonStateClient(self.path)

    def test_memory_is_pruned_to_latest_rows(self) -> None:
        client = JsonStateClient(self.path, prune_memory=3)
        for index in range(5):
            client.insert("memory_entries", {"text": f"baat {index}"})
        rows = client.select("memory_entries", {"order": "id.asc"})
        self.assertEqual([r["text"] for r in rows], ["baat 2", "baat 3", "baat 4"])

    def test_store_classes_work_on_the_file(self) -> None:
        client = JsonStateClient(self.path)
        conversations = ConversationStore(client)
        conversations.save(CHAT, [], None, 42)
        self.assertEqual(conversations.load(CHAT).last_update_id, 42)

        memory = SupabaseMemory(client)
        memory.append("yaad rakho ye baat", ["note"])
        self.assertTrue(memory.search("baat"))

        state = BotState(client)
        state.set("owner_chat_id", CHAT)
        self.assertEqual(state.get("owner_chat_id"), CHAT)

        task = TaskStore(client).create(CHAT, "kaam", ["step 1", "step 2"])
        self.assertGreater(task.id, 0)
        self.assertEqual(TaskStore(client).next_runnable().id, task.id)

    def test_open_state_prefers_supabase_when_keys_present(self) -> None:
        client = open_state(
            {"SUPABASE_URL": "https://demo.supabase.co", "SUPABASE_SERVICE_KEY": "k"}
        )
        self.assertNotIsInstance(client, JsonStateClient)
        self.assertIn("supabase", state_label(client))

    def test_open_state_falls_back_to_file(self) -> None:
        client = open_state({"STATE_FILE": str(self.path)})
        self.assertIsInstance(client, JsonStateClient)
        self.assertEqual(client.path, self.path)


class OwnerBindTest(unittest.TestCase):
    """Pehla message karne wala owner banta hai, aur wahi state me rehta hai."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state_file = self.root / "state" / "state.json"

    def env(self) -> dict[str, str]:
        return {
            "MODEL_PROVIDER": "mock",
            "TELEGRAM_BOT_TOKEN": "test-token",
            "WORKSPACE_DIR": str(self.root / "workspace"),
            "STATE_FILE": str(self.state_file),
            "LOG_LEVEL": "CRITICAL",
            "LOG_FORMAT": "text",
        }

    def run_poll(self, ctx: job.JobContext) -> int:
        env = dict(self.env())
        with mock.patch.object(job, "build_context", return_value=ctx), \
             mock.patch.object(poll_job, "build_context", return_value=ctx):
            return poll_job.run(env=env)

    def test_first_chat_becomes_owner_and_is_saved(self) -> None:
        telegram = FakePollTelegram([[text_update(10, "namaste")]])
        ctx = job.build_context(self.env(), telegram=telegram)
        self.assertEqual(sorted(ctx.effective_policy().owners), [])

        code = self.run_poll(ctx)

        self.assertEqual(code, 0)
        self.assertEqual(telegram.last_text, ctx.runtime.provider.default_text)
        self.assertEqual(sorted(ctx.effective_policy().owners), [CHAT])
        saved = json.loads(self.state_file.read_text(encoding="utf-8"))
        values = [r.get("value") for r in saved["tables"]["bot_state"] if r.get("key") == "owner_chat_id"]
        self.assertEqual(values, [CHAT])

    def test_bound_owner_survives_a_new_process(self) -> None:
        first = FakePollTelegram([[text_update(10, "namaste")]])
        self.run_poll(job.build_context(self.env(), telegram=first))

        # Naya run, naya context - state file se owner wapas milta hai.
        second = FakePollTelegram([[text_update(11, "hello", chat_id=OTHER)]])
        ctx = job.build_context(self.env(), telegram=second)
        self.assertEqual(sorted(ctx.effective_policy().owners), [CHAT])
        code = self.run_poll(ctx)

        self.assertEqual(code, 0)
        # Doosra chat stranger hai: canned jawab, koi model call nahi.
        self.assertEqual(ctx.runtime.provider.calls, [])
        self.assertEqual(second.sent[0]["chat_id"], OTHER)
        self.assertIn("private", second.sent[0]["text"].lower())
        saved = json.loads(self.state_file.read_text(encoding="utf-8"))
        values = [r.get("value") for r in saved["tables"]["bot_state"] if r.get("key") == "owner_chat_id"]
        self.assertEqual(values, [CHAT], "binding dobara nahi badalti")

    def test_autobind_can_be_switched_off(self) -> None:
        env = dict(self.env())
        env["OWNER_AUTOBIND"] = "false"
        telegram = FakePollTelegram([[text_update(10, "namaste")]])
        ctx = job.build_context(env, telegram=telegram)
        self.run_poll(ctx)
        self.assertEqual(sorted(ctx.effective_policy().owners), [])
        self.assertIn("chat id", telegram.last_text.lower())

    def test_allowlist_secret_wins_over_autobind(self) -> None:
        env = dict(self.env())
        env["TELEGRAM_ALLOWED_CHAT_IDS"] = str(CHAT)
        telegram = FakePollTelegram([[text_update(10, "namaste", chat_id=OTHER)]])
        ctx = job.build_context(env, telegram=telegram)
        self.assertEqual(sorted(ctx.effective_policy().owners), [CHAT])
        self.run_poll(ctx)
        self.assertEqual(ctx.runtime.provider.calls, [], "stranger pe model call nahi")


class PreflightTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state_file = self.root / "state" / "state.json"

    class GoodTelegram:
        def __init__(self, token: str):
            self.token = token

        def get_me(self):
            return {"id": 1, "username": "aarav_test_bot"}

        def get_webhook_info(self):
            return {"url": ""}

    class BadTelegram:
        def __init__(self, token: str):
            pass

        def get_me(self):
            raise TelegramError("getMe: HTTP 401 Unauthorized")

    def base_env(self) -> dict[str, str]:
        return {
            "TELEGRAM_BOT_TOKEN": "t",
            "MODEL_PROVIDER": "mock",
            "STATE_FILE": str(self.state_file),
            "WORKSPACE_DIR": str(self.root / "ws"),
        }

    def run_preflight(self, env, factory):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = preflight.run(env, telegram_factory=factory)
        return code, out.getvalue(), err.getvalue()

    def test_all_good(self) -> None:
        code, out, err = self.run_preflight(self.base_env(), self.GoodTelegram)
        self.assertEqual(code, 0, err)
        self.assertIn("preflight ok", out)
        # username log me mask hota hai (public repo ke log public hote hain)
        self.assertIn("aar*******_bot", out)
        self.assertNotIn("aarav_test_bot", out)

    def test_bad_token_fails_loudly(self) -> None:
        code, _out, err = self.run_preflight(self.base_env(), self.BadTelegram)
        self.assertEqual(code, 1)
        self.assertIn("::error", err)
        self.assertIn("reject", err)

    def test_missing_model_key_fails_loudly(self) -> None:
        env = self.base_env()
        env["MODEL_PROVIDER"] = "auto"
        code, _out, err = self.run_preflight(env, self.GoodTelegram)
        self.assertEqual(code, 1)
        self.assertIn("::error", err)
        self.assertIn("NVIDIA_API_KEY", err)

    def test_nvidia_key_is_accepted_for_auto(self) -> None:
        env = self.base_env()
        env["MODEL_PROVIDER"] = "auto"
        env["NVIDIA_API_KEY"] = "nvapi-test"
        code, out, err = self.run_preflight(env, self.GoodTelegram)
        self.assertEqual(code, 0, err)
        self.assertIn("nvidia", out)
        self.assertIn("nvidia/nemotron-3.5-bolt-e4b", out)

    def test_webhook_is_reported(self) -> None:
        class HookedTelegram(self.GoodTelegram):
            def get_webhook_info(self):
                return {"url": "https://example.com/hook"}

        code, _out, err = self.run_preflight(self.base_env(), HookedTelegram)
        self.assertEqual(code, 1)
        self.assertIn("webhook", err.lower())


if __name__ == "__main__":
    unittest.main()

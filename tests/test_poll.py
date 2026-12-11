"""Poll-mode tests: getUpdates -> turn -> offset, bina network."""

from __future__ import annotations

import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.config import Config
from agent.jobs import poll as poll_job
from agent.jobs import turn as job
from agent.models.base import ModelReply
from agent.models.mock import MockProvider
from agent.runtime import AgentRuntime
from agent.store import BotState, ConversationStore, SupabaseMemory
from agent.telegram import TelegramError
from agent.tools import build_default_registry
from tests.helpers import FakeSupabase, FakeTelegram

CHAT = 424242


class FakePollTelegram(FakeTelegram):
    """getUpdates deta hai; sendMessage pehle jaisa hi record karta hai."""

    def __init__(self, batches=None, error: str | None = None):
        super().__init__()
        self.batches = list(batches or [])
        self.error = error
        self.offsets: list[int] = []

    def get_updates(self, offset: int = 0, timeout: int = 0):
        self.offsets.append(offset)
        if self.error:
            raise TelegramError(self.error)
        if not self.batches:
            return []
        return self.batches.pop(0)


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


def callback_update(update_id: int, data: str = "confirm:yes", chat_id: int = CHAT) -> dict:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb{update_id}",
            "data": data,
            "from": {"id": chat_id},
            "message": {"message_id": update_id, "chat": {"id": chat_id}, "text": "?"},
        },
    }


class PollTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def make_ctx(self, telegram, script=None):
        config = Config.from_mapping(
            {
                "MODEL_PROVIDER": "mock",
                "TELEGRAM_BOT_TOKEN": "test-token",
                "TELEGRAM_ALLOWED_CHAT_IDS": str(CHAT),
                "WORKSPACE_DIR": str(self.root / "workspace"),
            },
            base_dir=self.root,
        )
        config.prepare()
        fake = FakeSupabase()
        memory = SupabaseMemory(fake)
        provider = MockProvider(script or [])
        runtime = AgentRuntime(
            provider=provider,
            registry=build_default_registry(config.workspace_dir, memory),  # type: ignore[arg-type]
            memory=memory,  # type: ignore[arg-type]
            max_steps=4,
            history_limit=20,
        )
        ctx = job.JobContext(
            config=config,
            supabase=fake,
            conversations=ConversationStore(fake),
            memory=memory,
            telegram=telegram,
            runtime=runtime,
            logger=logging.getLogger("test.poll"),
        )
        return ctx, fake, provider

    def run_poll(self, ctx, fake):
        env = {"LOG_LEVEL": "CRITICAL"}
        with mock.patch.object(job, "build_context", return_value=ctx), \
             mock.patch.object(poll_job, "build_context", return_value=ctx):
            return poll_job.run(env=env)


class PollRunTest(PollTestBase):
    def test_message_is_processed_and_offset_saved(self) -> None:
        telegram = FakePollTelegram([[text_update(100, "bhai kya haal")]])
        ctx, fake, provider = self.make_ctx(telegram, [ModelReply(text="Sab badhiya.")])

        code = self.run_poll(ctx, fake)

        self.assertEqual(code, 0)
        self.assertEqual(telegram.last_text, "Sab badhiya.")
        self.assertEqual(BotState(fake).get("telegram_offset"), 101)
        self.assertEqual(ctx.conversations.load(CHAT).last_update_id, 100)
        # doosri call khaali - loop ruk gaya
        self.assertGreaterEqual(len(telegram.offsets), 2)

    def test_second_run_is_a_noop(self) -> None:
        telegram = FakePollTelegram([[text_update(100)]])
        ctx, fake, provider = self.make_ctx(telegram, [ModelReply(text="pehla")])
        self.run_poll(ctx, fake)
        sent_before = len(telegram.sent)

        telegram.batches = [[text_update(100)]]  # Telegram ne wahi update dobara diya
        code = self.run_poll(ctx, fake)

        self.assertEqual(code, 0)
        self.assertEqual(len(telegram.sent), sent_before, "duplicate update pe dobara jawab nahi")
        self.assertEqual(BotState(fake).get("telegram_offset"), 101)

    def test_stranger_gets_canned_reply_and_offset_advances(self) -> None:
        telegram = FakePollTelegram([[text_update(200, "hello", chat_id=999)]])
        ctx, fake, provider = self.make_ctx(telegram, [ModelReply(text="nahi")])

        code = self.run_poll(ctx, fake)

        self.assertEqual(code, 0)
        self.assertEqual(provider.calls, [], "stranger pe model call nahi")
        self.assertEqual(telegram.sent[0]["chat_id"], 999)
        self.assertIn("private", telegram.sent[0]["text"].lower())
        self.assertEqual(BotState(fake).get("telegram_offset"), 201)

    def test_photo_without_media_support_gets_a_clear_reply(self) -> None:
        photo = {
            "update_id": 300,
            "message": {"message_id": 3, "chat": {"id": CHAT}, "photo": [{"file_id": "x"}]},
        }
        telegram = FakePollTelegram([[photo]])
        ctx, fake, provider = self.make_ctx(telegram, [ModelReply(text="nahi")])
        code = self.run_poll(ctx, fake)
        self.assertEqual(code, 0)
        self.assertIn("support nahi", telegram.last_text)
        self.assertEqual(provider.calls, [], "media ke liye text model call nahi hona chahiye")
        self.assertEqual(BotState(fake).get("telegram_offset"), 301)

    def test_callback_confirmation_round_trip(self) -> None:
        telegram = FakePollTelegram([[text_update(400, "bhej do")]])
        ctx, fake, provider = self.make_ctx(telegram)
        executed: list[dict] = []

        from agent.tools.base import SIDE_EFFECT_OUTBOUND, Tool, ToolRegistry, ToolResult

        def send_note(args):
            executed.append(dict(args))
            return ToolResult.success("bhej diya")

        ctx.runtime.registry = ToolRegistry.from_tools(
            [
                Tool(
                    name="send_note",
                    description="note",
                    parameters={"type": "object", "properties": {"to": {"type": "string"}}, "required": ["to"]},
                    handler=send_note,
                    side_effects=SIDE_EFFECT_OUTBOUND,
                )
            ]
        )
        from agent.models.base import ToolCall

        provider.script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="send_note", arguments={"to": "ravi"})]),
            ModelReply(text="Bhej diya."),
        ]

        self.run_poll(ctx, fake)
        self.assertEqual(executed, [])
        self.assertIsNotNone(telegram.sent[-1]["reply_markup"])
        self.assertIsNotNone(ctx.conversations.load(CHAT).pending)

        # Agla run (5 min baad) - button dab chuka hai
        telegram.batches = [[callback_update(401)]]
        self.run_poll(ctx, fake)
        self.assertEqual(executed, [{"to": "ravi"}])
        self.assertEqual(telegram.last_text, "Bhej diya.")
        self.assertIsNone(ctx.conversations.load(CHAT).pending)
        self.assertEqual(BotState(fake).get("telegram_offset"), 402)

    def test_webhook_conflict_gives_clear_hint(self) -> None:
        telegram = FakePollTelegram(error="getUpdates: HTTP 409 Conflict: can't use getUpdates while webhook is active")
        ctx, fake, _ = self.make_ctx(telegram)
        with mock.patch("sys.stderr"):
            code = self.run_poll(ctx, fake)
        self.assertEqual(code, 3)

    def test_get_updates_failure_is_nonzero(self) -> None:
        telegram = FakePollTelegram(error="getUpdates: network error: down")
        ctx, fake, _ = self.make_ctx(telegram)
        self.assertEqual(self.run_poll(ctx, fake), 1)

    def test_max_updates_per_run(self) -> None:
        batch = [text_update(500 + i) for i in range(30)]
        telegram = FakePollTelegram([batch, batch])
        ctx, fake, provider = self.make_ctx(telegram, [ModelReply(text="ok")] * 60)
        code = self.run_poll(ctx, fake)
        self.assertEqual(code, 0)
        self.assertLessEqual(len(telegram.sent), poll_job.MAX_UPDATES_PER_RUN)


if __name__ == "__main__":
    unittest.main()

"""Turn job tests: ek inbox row -> model + tools -> Telegram + Supabase.

Sab kuch in-memory: FakeSupabase, FakeTelegram, MockProvider.
"""

from __future__ import annotations

import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.config import Config
from agent.jobs import turn as job
from agent.models.base import ModelError, ModelReply, ToolCall
from agent.models.mock import MockProvider
from agent.runtime import AgentRuntime
from agent.state import JsonStateClient
from agent.store import ConversationStore, SupabaseMemory
from agent.tools import build_default_registry
from agent.tools.base import SIDE_EFFECT_OUTBOUND, Tool, ToolRegistry, ToolResult
from tests.helpers import FakeSupabase, FakeTelegram, inbox_row

CHAT = 424242


class BoomProvider:
    name = "boom"

    def complete(self, *_args, **_kwargs):
        raise ModelError("quota khatam ho gaya")


class JobTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def make_ctx(self, script=None, telegram=None, provider=None, registry=None):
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
        provider = provider or MockProvider(script or [])
        registry = registry or build_default_registry(config.workspace_dir, memory)  # type: ignore[arg-type]
        runtime = AgentRuntime(
            provider=provider,
            registry=registry,
            memory=memory,  # type: ignore[arg-type]
            max_steps=4,
            history_limit=20,
        )
        ctx = job.JobContext(
            config=config,
            supabase=fake,
            conversations=ConversationStore(fake),
            memory=memory,
            telegram=telegram or FakeTelegram(),
            runtime=runtime,
            logger=logging.getLogger("test.job"),
        )
        return ctx, fake, provider

    def put_row(self, fake, **kwargs):
        row = inbox_row(**kwargs)
        stored = fake.insert("inbox", row)
        return stored[0]


class FullTurnTest(JobTestBase):
    def test_turn_with_tool_call(self) -> None:
        script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="memory_append", arguments={"text": "chai pasand hai"})]),
            ModelReply(text="Yaad rakh liya."),
        ]
        ctx, fake, provider = self.make_ctx(script)
        row = self.put_row(fake, update_id=100, chat_id=CHAT, text="yaad rakhna mujhe chai pasand hai")

        status = job.process_row(ctx, row)

        self.assertEqual(status, "ok")
        self.assertEqual(ctx.telegram.last_text, "Yaad rakh liya.")
        self.assertEqual(fake.tables["inbox"], [], "process hone ke baad row hatni chahiye")
        state = ctx.conversations.load(CHAT)
        self.assertEqual(state.last_update_id, 100)
        self.assertEqual([m.role for m in state.messages], ["user", "assistant", "tool", "assistant"])
        self.assertEqual(len(fake.tables["memory_entries"]), 1)
        self.assertIn("chai pasand", fake.tables["memory_entries"][0]["text"])
        self.assertEqual(len(provider.calls), 2)

    def test_second_turn_has_history(self) -> None:
        ctx, fake, provider = self.make_ctx([ModelReply(text="pehla"), ModelReply(text="doosra")])
        job.process_row(ctx, self.put_row(fake, update_id=1, chat_id=CHAT, text="sawaal 1"))
        job.process_row(ctx, self.put_row(fake, update_id=2, chat_id=CHAT, text="sawaal 2"))
        roles = [m.role for m in provider.calls[-1]["messages"]]
        self.assertEqual(roles, ["user", "assistant", "user"])

    def test_duplicate_update_is_skipped(self) -> None:
        ctx, fake, provider = self.make_ctx([ModelReply(text="x")])
        ctx.conversations.save(CHAT, [], None, 500)
        row = self.put_row(fake, update_id=400, chat_id=CHAT)
        status = job.process_row(ctx, row)
        self.assertEqual(status, "duplicate")
        self.assertEqual(provider.calls, [])
        self.assertEqual(fake.tables["inbox"], [])

    def test_stranger_gets_canned_reply_and_owner_is_notified(self) -> None:
        ctx, fake, provider = self.make_ctx([ModelReply(text="x")])
        row = self.put_row(fake, update_id=7, chat_id=999, text="hello bhai")
        status = job.process_row(ctx, row)

        self.assertEqual(status, "stranger")
        self.assertEqual(provider.calls, [], "stranger pe model call nahi hona chahiye")
        self.assertEqual(ctx.telegram.sent[0]["chat_id"], 999)
        self.assertIn("private", ctx.telegram.sent[0]["text"].lower())
        self.assertEqual(ctx.telegram.sent[1]["chat_id"], CHAT)
        self.assertIn("999", ctx.telegram.sent[1]["text"])
        self.assertEqual(fake.tables["inbox"], [])

    def test_stranger_notice_is_once_per_day(self) -> None:
        ctx, fake, _ = self.make_ctx([ModelReply(text="x")])
        job.process_row(ctx, self.put_row(fake, update_id=8, chat_id=999, text="pehla"))
        sent_after_first = len(ctx.telegram.sent)
        job.process_row(ctx, self.put_row(fake, update_id=9, chat_id=999, text="doosra"))
        notices = [m for m in ctx.telegram.sent if m["chat_id"] == CHAT]
        self.assertEqual(len(notices), 1)
        self.assertEqual(len(ctx.telegram.sent), sent_after_first + 1)

    def test_claim_prevents_double_processing(self) -> None:
        ctx, fake, _ = self.make_ctx([ModelReply(text="x")])
        row = self.put_row(fake, update_id=8, chat_id=CHAT)
        fake.update("inbox", {"id": f"eq.{row['id']}"}, {"processed": True})
        self.assertEqual(job.process_row(ctx, row), "already-claimed")

    def test_send_failure_releases_row(self) -> None:
        ctx, fake, _ = self.make_ctx([ModelReply(text="jawab")], telegram=FakeTelegram(fail=True))
        row = self.put_row(fake, update_id=9, chat_id=CHAT)
        status = job.process_row(ctx, row)
        self.assertEqual(status, "send-failed")
        self.assertEqual(len(fake.tables["inbox"]), 1)
        self.assertFalse(fake.tables["inbox"][0]["processed"])

    def test_model_error_tells_user(self) -> None:
        ctx, fake, _ = self.make_ctx(provider=BoomProvider())
        row = self.put_row(fake, update_id=10, chat_id=CHAT)
        status = job.process_row(ctx, row)
        self.assertEqual(status, "model-error")
        self.assertIn("quota khatam", ctx.telegram.last_text)
        self.assertEqual(fake.tables["inbox"], [])


class ConfirmationTest(JobTestBase):
    def build_registry(self, ctx):
        self.executed: list[dict] = []

        def send_note(args):
            self.executed.append(dict(args))
            return ToolResult.success("bhej diya")

        return ToolRegistry.from_tools(
            [
                Tool(
                    name="send_note",
                    description="kisi ko note bhejo",
                    parameters={
                        "type": "object",
                        "properties": {"to": {"type": "string"}},
                        "required": ["to"],
                    },
                    handler=send_note,
                    side_effects=SIDE_EFFECT_OUTBOUND,
                )
            ]
        )

    def test_pending_survives_between_runs_and_runs_on_yes(self) -> None:
        ctx, fake, provider = self.make_ctx()
        registry = self.build_registry(ctx)
        ctx.runtime.registry = registry
        provider.script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="send_note", arguments={"to": "ravi"})]),
            ModelReply(text="Bhej diya bhai."),
        ]

        first = job.process_row(ctx, self.put_row(fake, update_id=1, chat_id=CHAT, text="ravi ko bhej do"))
        self.assertEqual(first, "ok")
        self.assertEqual(self.executed, [])
        self.assertEqual(ctx.telegram.sent[-1]["reply_markup"], job.CONFIRM_KEYBOARD)
        # Pending DB me save hua
        state = ctx.conversations.load(CHAT)
        self.assertIsNotNone(state.pending)
        self.assertEqual(state.pending["call"]["name"], "send_note")

        second = job.process_row(
            ctx,
            self.put_row(fake, update_id=2, chat_id=CHAT, kind="callback", callback_data="confirm:yes"),
        )
        self.assertEqual(second, "ok")
        self.assertEqual(self.executed, [{"to": "ravi"}])
        self.assertEqual(ctx.telegram.last_text, "Bhej diya bhai.")
        self.assertIsNone(ctx.conversations.load(CHAT).pending)

    def test_no_means_no(self) -> None:
        ctx, fake, provider = self.make_ctx()
        ctx.runtime.registry = self.build_registry(ctx)
        provider.script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="send_note", arguments={"to": "ravi"})]),
            ModelReply(text="Theek hai, nahi bheja."),
        ]
        job.process_row(ctx, self.put_row(fake, update_id=1, chat_id=CHAT, text="ravi ko bhej do"))
        job.process_row(
            ctx,
            self.put_row(fake, update_id=2, chat_id=CHAT, kind="callback", callback_data="confirm:no"),
        )
        self.assertEqual(self.executed, [])
        self.assertIn("nahi bheja", ctx.telegram.last_text)


class RunTest(JobTestBase):
    def test_drain_processes_pending_rows(self) -> None:
        ctx, fake, provider = self.make_ctx([ModelReply(text="a"), ModelReply(text="b")])
        fake.insert("inbox", inbox_row(update_id=1, chat_id=CHAT, text="ek"))
        fake.insert("inbox", inbox_row(update_id=2, chat_id=CHAT, text="do"))

        env = {"LOG_LEVEL": "CRITICAL", "MODEL_PROVIDER": "mock"}
        with mock.patch.object(job, "build_context", return_value=ctx):
            code = job.run(env=env)

        self.assertEqual(code, 0)
        self.assertEqual(fake.tables["inbox"], [])
        self.assertEqual(len(ctx.telegram.sent), 2)

    def test_run_with_update_id_missing_row_is_ok(self) -> None:
        ctx, fake, _ = self.make_ctx()
        env = {"LOG_LEVEL": "CRITICAL"}
        with mock.patch.object(job, "build_context", return_value=ctx):
            code = job.run(env=env, update_id=12345)
        self.assertEqual(code, 0)
        self.assertEqual(fake.tables["inbox"], [])

    def test_build_context_uses_state_file_without_supabase(self) -> None:
        # Supabase optional hai: keys na ho to state JSON file me jaati hai.
        state_file = self.root / "state" / "state.json"
        env = {
            "MODEL_PROVIDER": "mock",
            "TELEGRAM_BOT_TOKEN": "t",
            "TELEGRAM_ALLOWED_CHAT_IDS": str(CHAT),
            "WORKSPACE_DIR": str(self.root / "ws2"),
            "STATE_FILE": str(state_file),
        }
        ctx = job.build_context(env, telegram=FakeTelegram())
        self.assertIsInstance(ctx.supabase, JsonStateClient)
        self.assertEqual(ctx.supabase.path, state_file)

    def test_build_context_wires_everything(self) -> None:
        env = {
            "MODEL_PROVIDER": "mock",
            "TELEGRAM_BOT_TOKEN": "t",
            "TELEGRAM_ALLOWED_CHAT_IDS": str(CHAT),
            "WORKSPACE_DIR": str(self.root / "ws3"),
            "SUPABASE_URL": "https://demo.supabase.co",
            "SUPABASE_SERVICE_KEY": "service-key",
        }
        ctx = job.build_context(env, telegram=FakeTelegram())
        self.assertEqual(ctx.config.allowed_chat_ids, [CHAT])
        self.assertIn("web_fetch", ctx.runtime.registry.names())
        self.assertIsInstance(ctx.memory, SupabaseMemory)


if __name__ == "__main__":
    unittest.main()

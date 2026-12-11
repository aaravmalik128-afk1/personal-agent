"""Smoke test: poora bot flow, bina network aur bina API key.

Kya check hota hai:
  - allowlist kaam karti hai (bahar wala kuch nahi chala sakta)
  - ek turn poora chalta hai: user -> model -> tool -> model -> jawab
  - memory tool asli file me likhta hai
  - outbound tool bina user ki permission ke nahi chalta (aur "Nahi" pe cancel)
  - /start, /reset, /memory, /status commands
  - `python -m agent --check` config validation pass karta hai
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.__main__ import main
from agent.bot import CONFIRM_KEYBOARD, NOT_ALLOWED_TEXT, Bot
from agent.config import Config
from agent.memory import MemoryStore
from agent.models.base import ModelReply, ToolCall
from agent.models.mock import MockProvider
from agent.runtime import AgentRuntime
from agent.tools import build_default_registry
from agent.tools.base import SIDE_EFFECT_OUTBOUND, Tool, ToolRegistry, ToolResult

CHAT_ID = 424242


class FakeTelegram:
    """Telegram ka nakli client - sab kuch memory me record."""

    def __init__(self, updates=None):
        self.updates = list(updates or [])
        self.sent: list[dict] = []
        self.callbacks_answered: list[str] = []
        self.commands: list = []

    def get_updates(self, offset: int = 0, timeout: int = 50):
        return self.updates

    def send_message(self, chat_id, text, reply_markup=None, parse_mode=None):
        self.sent.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
        return {"message_id": len(self.sent)}

    def answer_callback_query(self, callback_id: str, text: str = "") -> None:
        self.callbacks_answered.append(callback_id)

    def set_my_commands(self, commands) -> None:
        self.commands = list(commands)

    @property
    def last_text(self) -> str:
        return self.sent[-1]["text"] if self.sent else ""


def message_update(text: str, chat_id: int = CHAT_ID, update_id: int = 1) -> dict:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 0,
            "text": text,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": chat_id, "is_bot": False, "first_name": "Aarav"},
        },
    }


def callback_update(data: str, chat_id: int = CHAT_ID, update_id: int = 2) -> dict:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb{update_id}",
            "data": data,
            "from": {"id": chat_id, "is_bot": False},
            "message": {"message_id": 1, "chat": {"id": chat_id, "type": "private"}, "text": "..."},
        },
    }


class SmokeTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = Config.from_mapping(
            {
                "MODEL_PROVIDER": "mock",
                "TELEGRAM_BOT_TOKEN": "test-token",
                "TELEGRAM_ALLOWED_CHAT_IDS": str(CHAT_ID),
                "WORKSPACE_DIR": str(self.root / "workspace"),
                "LOG_LEVEL": "CRITICAL",
            },
            base_dir=self.root,
        )
        self.config.prepare()
        self.memory = MemoryStore(self.config.memory_file)

    def make_runtime(self, script, registry=None) -> tuple[AgentRuntime, MockProvider]:
        provider = MockProvider(script)
        registry = registry or build_default_registry(self.config.workspace_dir, self.memory)
        runtime = AgentRuntime(
            provider=provider,
            registry=registry,
            memory=self.memory,
            max_steps=4,
            history_limit=20,
        )
        return runtime, provider

    def make_bot(self, runtime, telegram=None) -> Bot:
        telegram = telegram or FakeTelegram()
        return Bot(config=self.config, runtime=runtime, telegram=telegram)


class FullTurnTest(SmokeTestBase):
    def test_user_message_with_tool_call(self) -> None:
        script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="memory_append", arguments={"text": "kal 5 baje call hai"})]),
            ModelReply(text="Yaad rakh liya bhai: kal 5 baje call hai."),
        ]
        runtime, provider = self.make_runtime(script)
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)

        bot.handle_update(message_update("yaad rakhna kal 5 baje call hai"))

        self.assertEqual(len(telegram.sent), 1)
        self.assertIn("Yaad rakh liya", telegram.last_text)
        # memory me asli file me likha gaya
        self.assertIn("kal 5 baje call hai", self.config.memory_file.read_text(encoding="utf-8"))
        # do model calls: pehla tool maanga, doosra final jawab
        self.assertEqual(len(provider.calls), 2)
        # doosre call me tool ka result message tha
        second_messages = provider.calls[1]["messages"]
        self.assertEqual(second_messages[-1].role, "tool")
        self.assertIn("save ho gaya", second_messages[-1].text)
        # tools ka spec model ko diya gaya
        self.assertTrue(provider.calls[0]["tools"])

    def test_plain_answer_without_tools(self) -> None:
        runtime, provider = self.make_runtime([ModelReply(text="Haan bhai, sab theek hai.")])
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(message_update("kya haal"))
        self.assertEqual(telegram.last_text, "Haan bhai, sab theek hai.")
        self.assertEqual(len(provider.calls), 1)

    def test_history_remembers_previous_turn(self) -> None:
        runtime, provider = self.make_runtime(
            [ModelReply(text="Pehla jawab"), ModelReply(text="Doosra jawab")]
        )
        bot = self.make_bot(runtime, FakeTelegram())
        bot.handle_update(message_update("pehla sawaal", update_id=1))
        bot.handle_update(message_update("doosra sawaal", update_id=2))
        messages = provider.calls[1]["messages"]
        roles = [m.role for m in messages]
        self.assertEqual(roles, ["user", "assistant", "user"])

    def test_step_limit_stops_loop(self) -> None:
        # model hamesha tool maangta rahe
        loop_reply = ModelReply(text="", tool_calls=[ToolCall(id="c", name="memory_recent", arguments={})])
        runtime, provider = self.make_runtime([loop_reply] * 10)
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(message_update("loop karo"))
        self.assertIn("step limit", telegram.last_text)
        self.assertEqual(len(provider.calls), 4)


class AllowlistTest(SmokeTestBase):
    def test_unknown_chat_gets_private_reply_and_owner_is_notified(self) -> None:
        runtime, provider = self.make_runtime([ModelReply(text="should not happen")])
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(message_update("hello", chat_id=999))
        self.assertEqual(len(provider.calls), 0)
        self.assertIn("private", telegram.sent[0]["text"].lower())
        notice = telegram.sent[-1]
        self.assertEqual(notice["chat_id"], CHAT_ID)
        self.assertIn("999", notice["text"])

    def test_stranger_notice_only_once_per_day(self) -> None:
        runtime, provider = self.make_runtime([ModelReply(text="x")])
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(message_update("pehla", chat_id=999, update_id=1))
        bot.handle_update(message_update("doosra", chat_id=999, update_id=2))
        notices = [m for m in telegram.sent if m["chat_id"] == CHAT_ID]
        self.assertEqual(len(notices), 1)

    def test_empty_allowlist_shows_setup_help(self) -> None:
        config = Config.from_mapping(
            {"MODEL_PROVIDER": "mock", "WORKSPACE_DIR": str(self.root / "w2")},
            base_dir=self.root,
        )
        config.prepare()
        runtime, provider = self.make_runtime([ModelReply(text="no")])
        telegram = FakeTelegram()
        bot = Bot(config=config, runtime=runtime, telegram=telegram)
        bot.handle_update(message_update("hello"))
        self.assertEqual(len(provider.calls), 0)
        self.assertIn("private", telegram.last_text.lower())
        self.assertIn(str(CHAT_ID), telegram.last_text)

    def test_not_allowed_template_mentions_chat_id(self) -> None:
        self.assertIn("{chat_id}", NOT_ALLOWED_TEXT)


class ConfirmationTest(SmokeTestBase):
    def build_outbound_runtime(self, script):
        self.executed: list[dict] = []

        def send_note(args: dict) -> ToolResult:
            self.executed.append(dict(args))
            return ToolResult.success("note bhej diya")

        tools = [
            Tool(
                name="send_note",
                description="kisi ko note bhejo",
                parameters={"type": "object", "properties": {"to": {"type": "string"}}, "required": ["to"]},
                handler=send_note,
                side_effects=SIDE_EFFECT_OUTBOUND,
                confirm_hint="Ye teesre bande ko message bhejta hai.",
            )
        ]
        registry = ToolRegistry.from_tools(tools)
        return self.make_runtime(script, registry=registry)

    def test_outbound_tool_waits_for_yes(self) -> None:
        script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="send_note", arguments={"to": "ravi"})]),
            ModelReply(text="Bhej diya bhai."),
        ]
        runtime, provider = self.build_outbound_runtime(script)
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)

        bot.handle_update(message_update("ravi ko note bhej do"))

        # Pehle sirf confirm poocha, tool nahi chala
        self.assertEqual(self.executed, [])
        self.assertEqual(telegram.sent[-1]["reply_markup"], CONFIRM_KEYBOARD)
        self.assertIn("Confirm chahiye", telegram.last_text)
        self.assertIn("send_note", telegram.last_text)

        # Ab "Haan" dabaya
        bot.handle_update(callback_update("confirm:yes"))
        self.assertEqual(self.executed, [{"to": "ravi"}])
        self.assertIn("Bhej diya", telegram.last_text)
        self.assertEqual(telegram.callbacks_answered, ["cb2"])

    def test_outbound_tool_cancelled_on_no(self) -> None:
        script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="send_note", arguments={"to": "ravi"})]),
            ModelReply(text="Theek hai, nahi bheja."),
        ]
        runtime, provider = self.build_outbound_runtime(script)
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)

        bot.handle_update(message_update("ravi ko note bhej do"))
        bot.handle_update(callback_update("confirm:no"))

        self.assertEqual(self.executed, [])
        self.assertIn("nahi bheja", telegram.last_text)
        tool_messages = [m for m in provider.calls[-1]["messages"] if m.role == "tool"]
        self.assertTrue(any("CANCELLED" in m.text for m in tool_messages))

    def test_model_cannot_skip_confirmation(self) -> None:
        runtime, _ = self.build_outbound_runtime([ModelReply(text="", tool_calls=[ToolCall(id="c", name="send_note", arguments={"to": "x"})])])
        reply = runtime.handle_user_message(CHAT_ID, "bhej do")
        self.assertTrue(reply.needs_confirmation)
        self.assertEqual(self.executed, [])
        # Koi confirmation pending na hone par bhi safe
        self.assertIn("pending", runtime.handle_confirmation(999, True).text)

    def test_new_message_drops_pending_confirmation(self) -> None:
        script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="send_note", arguments={"to": "ravi"})]),
            ModelReply(text="chalo aage"),
        ]
        runtime, _ = self.build_outbound_runtime(script)
        runtime.handle_user_message(CHAT_ID, "ravi ko bhej do")
        self.assertTrue(runtime.has_pending(CHAT_ID))
        runtime.handle_user_message(CHAT_ID, "rehne do, kuch aur baat")
        self.assertFalse(runtime.has_pending(CHAT_ID))
        self.assertEqual(self.executed, [])


class CommandTest(SmokeTestBase):
    def test_start_shows_chat_id(self) -> None:
        runtime, provider = self.make_runtime([])
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(message_update("/start"))
        self.assertIn(str(CHAT_ID), telegram.last_text)
        self.assertIn("/help", telegram.last_text)
        self.assertEqual(len(provider.calls), 0)

    def test_help(self) -> None:
        runtime, _ = self.make_runtime([])
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(message_update("/help"))
        self.assertIn("/reset", telegram.last_text)

    def test_reset_clears_history(self) -> None:
        runtime, provider = self.make_runtime([ModelReply(text="a"), ModelReply(text="b")])
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(message_update("pehla", update_id=1))
        bot.handle_update(message_update("/reset", update_id=2))
        bot.handle_update(message_update("naya", update_id=3))
        self.assertEqual([m.role for m in provider.calls[-1]["messages"]], ["user"])

    def test_memory_command(self) -> None:
        self.memory.append("test wali yaad")
        runtime, _ = self.make_runtime([])
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(message_update("/memory"))
        self.assertIn("test wali yaad", telegram.last_text)

    def test_status_command(self) -> None:
        runtime, _ = self.make_runtime([])
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(message_update("/status"))
        self.assertIn("mock", telegram.last_text)
        self.assertIn("web_fetch", telegram.last_text)

    def test_unknown_command(self) -> None:
        runtime, _ = self.make_runtime([])
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(message_update("/blah"))
        self.assertIn("/help", telegram.last_text)

    def test_non_text_message(self) -> None:
        runtime, _ = self.make_runtime([])
        telegram = FakeTelegram()
        bot = self.make_bot(runtime, telegram)
        bot.handle_update(
            {"update_id": 5, "message": {"message_id": 5, "chat": {"id": CHAT_ID}, "photo": [{"file_id": "x"}]}}
        )
        self.assertIn("text", telegram.last_text.lower())


class CliCheckTest(SmokeTestBase):
    def test_check_passes_with_mock_provider(self) -> None:
        env_file = self.root / ".env.test"
        env_file.write_text(
            "MODEL_PROVIDER=mock\n"
            "TELEGRAM_BOT_TOKEN=123:abc\n"
            f"TELEGRAM_ALLOWED_CHAT_IDS={CHAT_ID}\n"
            f"WORKSPACE_DIR={self.root / 'ws'}\n",
            encoding="utf-8",
        )
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith(("MODEL_", "TELEGRAM_", "GEMINI_", "OPENROUTER_", "WORKSPACE_"))}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            with mock.patch("sys.stdout"):  # print noise hatao
                code = main(["--env-file", str(env_file), "--check"])
        self.assertEqual(code, 0)

    def test_check_fails_without_key(self) -> None:
        env_file = self.root / ".env.bad"
        env_file.write_text(
            "MODEL_PROVIDER=gemini\nTELEGRAM_BOT_TOKEN=123:abc\n", encoding="utf-8"
        )
        clean_env = {k: v for k, v in os.environ.items() if not k.startswith(("MODEL_", "TELEGRAM_", "GEMINI_", "OPENROUTER_", "WORKSPACE_"))}
        with mock.patch.dict(os.environ, clean_env, clear=True):
            with mock.patch("sys.stdout"), mock.patch("sys.stderr"):
                code = main(["--env-file", str(env_file), "--check"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()

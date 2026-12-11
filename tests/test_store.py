"""Store tests: message serialization, conversation load/save, Supabase memory."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.models.base import Message, ModelReply, ToolCall
from agent.models.mock import MockProvider
from agent.runtime import AgentRuntime
from agent.store import (
    ConversationStore,
    SupabaseMemory,
    dict_to_message,
    message_to_dict,
)
from agent.tools import build_default_registry
from tests.helpers import FakeSupabase

CHAT = 424242


class SerializationTest(unittest.TestCase):
    def test_message_round_trip(self) -> None:
        original = Message(
            role="assistant",
            text="tool chala raha hoon",
            tool_calls=[ToolCall(id="c1", name="web_fetch", arguments={"url": "https://x.com"})],
        )
        again = dict_to_message(message_to_dict(original))
        self.assertEqual(again.role, "assistant")
        self.assertEqual(again.text, original.text)
        self.assertEqual(again.tool_calls[0].name, "web_fetch")
        self.assertEqual(again.tool_calls[0].arguments, {"url": "https://x.com"})

    def test_tool_message_round_trip(self) -> None:
        call = ToolCall(id="c9", name="file_read", arguments={"path": "a.txt"})
        original = Message.tool_result(call, "file ka text")
        again = dict_to_message(message_to_dict(original))
        self.assertEqual(again.role, "tool")
        self.assertEqual(again.tool_call_id, "c9")
        self.assertEqual(again.tool_name, "file_read")
        self.assertEqual(again.text, "file ka text")

    def test_garbage_row_does_not_crash(self) -> None:
        message = dict_to_message({"role": "assistant", "tool_calls": ["nonsense", {"name": "x"}]})
        self.assertEqual(message.role, "assistant")
        self.assertEqual([c.name for c in message.tool_calls], ["x"])


class ConversationStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeSupabase()
        self.store = ConversationStore(self.fake)

    def test_missing_chat_returns_empty_state(self) -> None:
        state = self.store.load(CHAT)
        self.assertEqual(state.messages, [])
        self.assertIsNone(state.pending)
        self.assertEqual(state.last_update_id, 0)

    def test_save_then_load(self) -> None:
        messages = [Message.user("pehla"), Message.assistant("jawab")]
        self.store.save(CHAT, messages, {"call": {"name": "x"}}, 11)
        state = self.store.load(CHAT)
        self.assertEqual([m.text for m in state.messages], ["pehla", "jawab"])
        self.assertEqual(state.pending, {"call": {"name": "x"}})
        self.assertEqual(state.last_update_id, 11)

    def test_save_twice_upserts_one_row(self) -> None:
        self.store.save(CHAT, [Message.user("a")], None, 1)
        self.store.save(CHAT, [Message.user("a"), Message.assistant("b")], None, 2)
        self.assertEqual(len(self.fake.tables["conversations"]), 1)
        self.assertEqual(self.store.load(CHAT).last_update_id, 2)

    def test_history_is_capped(self) -> None:
        messages = [Message.user(f"m{i}") for i in range(200)]
        self.store.save(CHAT, messages, None, 1)
        state = self.store.load(CHAT)
        self.assertLessEqual(len(state.messages), 80)
        self.assertEqual(state.messages[-1].text, "m199")


class SupabaseMemoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeSupabase()
        self.memory = SupabaseMemory(self.fake, chat_id=CHAT)

    def test_append_and_search(self) -> None:
        self.memory.append("Aarav ko chai pasand hai", tags=["preference"])
        self.memory.append("Veyra game ka next step multiplayer", tags=["project"])
        hits = self.memory.search("chai")
        self.assertEqual(len(hits), 1)
        self.assertIn("chai pasand", hits[0].text)
        self.assertEqual(hits[0].tags, ["preference"])

    def test_search_miss(self) -> None:
        self.memory.append("kuch aur")
        self.assertEqual(self.memory.search("zzzz"), [])

    def test_recent_returns_newest_last(self) -> None:
        self.memory.append("pehla")
        self.memory.append("doosra")
        recent = self.memory.recent(2)
        self.assertIn("doosra", recent[-1].text)

    def test_empty_append_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.memory.append("   ")

    def test_render_recent_and_stats(self) -> None:
        self.memory.append("ek baat")
        self.assertIn("ek baat", self.memory.render_recent(3))
        self.assertEqual(self.memory.stats()["entries"], 1)

    def test_works_inside_memory_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            registry = build_default_registry(Path(tmp), self.memory)  # type: ignore[arg-type]
            saved = registry.dispatch("memory_append", {"text": "kal exam hai"})
            self.assertTrue(saved.ok, saved.error)
            found = registry.dispatch("memory_search", {"query": "exam"})
            self.assertIn("kal exam hai", found.content)


class PendingStateTest(unittest.TestCase):
    """v2 me pending confirmation DB me jaata hai - usko serialize kar sakna chahiye."""

    def build_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry = build_default_registry(Path(tmp), SupabaseMemory(FakeSupabase()))
            return AgentRuntime(provider=MockProvider([]), registry=registry)

    def test_export_import_pending(self) -> None:
        runtime = self.build_runtime()
        runtime.import_pending(
            CHAT,
            {
                "call": {"id": "c1", "name": "send_note", "arguments": {"to": "ravi"}},
                "queue": [{"id": "c2", "name": "pay_upi", "arguments": {"amount": 10}}],
                "question": "Chalau?",
            },
        )
        self.assertTrue(runtime.has_pending(CHAT))
        exported = runtime.export_pending(CHAT)
        self.assertEqual(exported["call"]["name"], "send_note")
        self.assertEqual(exported["queue"][0]["arguments"], {"amount": 10})

        fresh = self.build_runtime()
        fresh.import_pending(CHAT, exported)
        self.assertTrue(fresh.has_pending(CHAT))

        fresh.import_pending(CHAT, None)
        self.assertFalse(fresh.has_pending(CHAT))

    def test_export_without_pending_is_none(self) -> None:
        runtime = self.build_runtime()
        self.assertIsNone(runtime.export_pending(CHAT))

    def test_history_import(self) -> None:
        runtime = self.build_runtime()
        runtime.import_history(CHAT, [Message.user("purana"), Message.assistant("jawab")])
        self.assertEqual(len(runtime.history(CHAT)), 2)


if __name__ == "__main__":
    unittest.main()

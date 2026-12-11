"""Permission tier tests: owner / trusted / stranger."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.config import Config
from agent.models.base import ModelReply, ToolCall
from agent.models.mock import MockProvider
from agent.policy import (
    STRANGER_REPLY,
    TIER_OWNER,
    TIER_STRANGER,
    TIER_TRUSTED,
    Policy,
    build_policy,
    stranger_reply,
)
from agent.runtime import AgentRuntime
from agent.tools import build_default_registry

OWNER = 111
TRUSTED = 222
STRANGER = 999


class TierTest(unittest.TestCase):
    def setUp(self) -> None:
        self.policy = build_policy(owners=[OWNER], trusted=[TRUSTED])

    def test_tiers(self) -> None:
        self.assertEqual(self.policy.tier(OWNER), TIER_OWNER)
        self.assertEqual(self.policy.tier(TRUSTED), TIER_TRUSTED)
        self.assertEqual(self.policy.tier(STRANGER), TIER_STRANGER)

    def test_can_talk(self) -> None:
        self.assertTrue(self.policy.can_talk(OWNER))
        self.assertTrue(self.policy.can_talk(TRUSTED))
        self.assertFalse(self.policy.can_talk(STRANGER))

    def test_owner_can_use_any_tool(self) -> None:
        for tool in ("file_write", "web_fetch", "browser_research", "memory_append"):
            allowed, _ = self.policy.can_use_tool(OWNER, tool)
            self.assertTrue(allowed, tool)

    def test_trusted_only_read_tools(self) -> None:
        for tool in ("memory_search", "memory_recent", "file_read", "file_list"):
            allowed, _ = self.policy.can_use_tool(TRUSTED, tool)
            self.assertTrue(allowed, tool)
        for tool in ("file_write", "memory_append", "web_fetch", "browser_research"):
            allowed, reason = self.policy.can_use_tool(TRUSTED, tool)
            self.assertFalse(allowed, tool)
            self.assertIn("owner", reason)

    def test_stranger_denied_everything(self) -> None:
        allowed, reason = self.policy.can_use_tool(STRANGER, "memory_search")
        self.assertFalse(allowed)
        self.assertIn("allowed nahi", reason)

    def test_custom_trusted_tools(self) -> None:
        policy = build_policy(owners=[OWNER], trusted=[TRUSTED], trusted_tools=["web_fetch"])
        self.assertTrue(policy.can_use_tool(TRUSTED, "web_fetch")[0])
        self.assertFalse(policy.can_use_tool(TRUSTED, "memory_search")[0])

    def test_allow_all(self) -> None:
        policy = Policy.allow_all()
        self.assertEqual(policy.tier(12345), TIER_OWNER)
        self.assertTrue(policy.can_use_tool(12345, "file_write")[0])

    def test_bad_chat_id_is_stranger(self) -> None:
        self.assertEqual(self.policy.tier("nonsense"), TIER_STRANGER)  # type: ignore[arg-type]


class StrangerReplyTest(unittest.TestCase):
    def test_private_when_owner_exists(self) -> None:
        self.assertEqual(stranger_reply([OWNER], STRANGER), STRANGER_REPLY)

    def test_setup_help_when_no_owner_yet(self) -> None:
        text = stranger_reply([], STRANGER)
        self.assertIn(str(STRANGER), text)
        self.assertIn("TELEGRAM_ALLOWED_CHAT_IDS", text)


class ConfigTierTest(unittest.TestCase):
    def test_trusted_and_tools_parsed(self) -> None:
        config = Config.from_mapping(
            {
                "TELEGRAM_ALLOWED_CHAT_IDS": "111",
                "TELEGRAM_TRUSTED_CHAT_IDS": "222, 333",
                "TRUSTED_TOOLS": "web_fetch, memory_search",
            }
        )
        self.assertEqual(config.allowed_chat_ids, [111])
        self.assertEqual(config.trusted_chat_ids, [222, 333])
        self.assertEqual(config.trusted_tools, ["web_fetch", "memory_search"])
        self.assertEqual(config.summary()["trusted_chat_ids"], [222, 333])


class RuntimePolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.workspace = Path(self.tmp.name) / "workspace"
        self.workspace.mkdir()

    def build(self, script, owners=(OWNER,), trusted=(TRUSTED,)):
        from agent.memory import MemoryStore

        memory = MemoryStore(Path(self.tmp.name) / "MEMORY.md")
        registry = build_default_registry(self.workspace, memory)
        provider = MockProvider(script)
        runtime = AgentRuntime(
            provider=provider,
            registry=registry,
            memory=memory,
            max_steps=3,
            policy=build_policy(owners=list(owners), trusted=list(trusted)),
        )
        return runtime, provider

    def test_trusted_cannot_write_files(self) -> None:
        script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="file_write", arguments={"path": "x.txt", "content": "hack"})]),
            ModelReply(text="Ye mujhe allowed nahi hai."),
        ]
        runtime, provider = self.build(script)
        reply = runtime.handle_user_message(TRUSTED, "x.txt me kuch likho")

        self.assertFalse((self.workspace / "x.txt").exists(), "file nahi banni chahiye")
        tool_messages = [m for m in provider.calls[-1]["messages"] if m.role == "tool"]
        self.assertTrue(any(m.text.startswith("DENIED") for m in tool_messages))
        self.assertIn("allowed nahi", reply.text)

    def test_trusted_can_search_memory(self) -> None:
        script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="memory_search", arguments={"query": "chai"})]),
            ModelReply(text="Kuch nahi mila."),
        ]
        runtime, provider = self.build(script)
        runtime.handle_user_message(TRUSTED, "chai ke baare me dhoondho")
        tool_messages = [m for m in provider.calls[-1]["messages"] if m.role == "tool"]
        self.assertFalse(any(m.text.startswith("DENIED") for m in tool_messages))

    def test_owner_can_write_files(self) -> None:
        script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="file_write", arguments={"path": "ok.txt", "content": "hello"})]),
            ModelReply(text="Likh diya."),
        ]
        runtime, _ = self.build(script)
        runtime.handle_user_message(OWNER, "ok.txt banao")
        self.assertTrue((self.workspace / "ok.txt").exists())

    def test_stranger_denied_before_model(self) -> None:
        """Job/bot stranger ko model tak bhejta hi nahi; runtime bhi mana karta hai."""
        runtime, provider = self.build([ModelReply(text="x")])
        self.assertFalse(runtime.policy.can_talk(STRANGER))
        self.assertEqual(provider.calls, [])


if __name__ == "__main__":
    unittest.main()

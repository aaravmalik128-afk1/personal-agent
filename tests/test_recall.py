"""Recall tests: ranking, scopes, aur chat documents."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from agent.models.base import Message
from agent.recall import Document, Recaller, format_hits, rank_documents
from agent.store import ConversationStore, SupabaseMemory
from agent.tools.memory_tool import build_memory_tools
from tests.helpers import FakeSupabase

CHAT = 424242
NOW = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)


def days_ago(days: int) -> str:
    return (NOW - timedelta(days=days)).isoformat(timespec="seconds")


class RankingTest(unittest.TestCase):
    def test_more_hits_beat_fewer(self) -> None:
        docs = [
            Document(kind="note", text="chai pasand hai", ts=days_ago(1)),
            Document(kind="note", text="chai chai pasand hai, subah chai", ts=days_ago(1)),
        ]
        hits = rank_documents(docs, "chai pasand", limit=5, now=NOW)
        self.assertEqual(len(hits), 2)
        self.assertIn("subah chai", hits[0].document.text)

    def test_half_coverage_rule_for_long_queries(self) -> None:
        docs = [
            Document(kind="note", text="python", ts=days_ago(1)),
            Document(kind="note", text="python telegram bot", ts=days_ago(1)),
        ]
        hits = rank_documents(docs, "python telegram bot", limit=5, now=NOW)
        self.assertEqual(len(hits), 1, "sirf ek word milne pe hit nahi hona chahiye")
        self.assertIn("telegram", hits[0].document.text)

    def test_notes_outrank_agent_messages(self) -> None:
        docs = [
            Document(kind="note", text="exam kal hai", ts=days_ago(1)),
            Document(kind="chat", role="assistant", text="exam kal hai", ts=days_ago(1)),
        ]
        hits = rank_documents(docs, "exam kal", limit=5, now=NOW)
        self.assertEqual(hits[0].document.kind, "note")

    def test_user_message_outranks_agent_message(self) -> None:
        docs = [
            Document(kind="chat", role="assistant", text="kal call hai", ts=days_ago(1)),
            Document(kind="chat", role="user", text="kal call hai", ts=days_ago(1)),
        ]
        hits = rank_documents(docs, "kal call", limit=5, now=NOW)
        self.assertEqual(hits[0].document.role, "user")

    def test_recency_breaks_ties(self) -> None:
        docs = [
            Document(kind="chat", role="user", text="project veyra", ts=days_ago(90)),
            Document(kind="chat", role="user", text="project veyra", ts=days_ago(1)),
        ]
        hits = rank_documents(docs, "project veyra", limit=5, now=NOW)
        self.assertEqual(hits[0].document.ts, days_ago(1))

    def test_empty_query_and_zero_limit(self) -> None:
        docs = [Document(kind="note", text="kuch")]
        self.assertEqual(rank_documents(docs, "", now=NOW), [])
        self.assertEqual(rank_documents(docs, "a", now=NOW), [])
        self.assertEqual(rank_documents(docs, "kuch", limit=0, now=NOW), [])

    def test_bad_timestamp_does_not_crash(self) -> None:
        docs = [Document(kind="note", text="chai", ts="not-a-date")]
        hits = rank_documents(docs, "chai", now=NOW)
        self.assertEqual(len(hits), 1)

    def test_format_hits(self) -> None:
        hits = rank_documents(
            [Document(kind="note", text="chai pasand hai", ts=days_ago(2))], "chai", now=NOW
        )
        text = format_hits(hits, "chai")
        self.assertIn("1 result", text)
        self.assertIn("[note", text)
        self.assertIn("chai pasand hai", text)
        self.assertIn("nahi mila", format_hits([], "zzz"))


class RecallerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.notes = [Document(kind="note", text="chai pasand hai", ts=days_ago(1))]
        self.chats = [Document(kind="chat", role="user", text="kal chai peene chalna", ts=days_ago(2))]

    def test_scope_all_includes_both(self) -> None:
        recaller = Recaller(lambda: self.notes, lambda: self.chats)
        kinds = {hit.document.kind for hit in recaller.search("chai", limit=5)}
        self.assertEqual(kinds, {"note", "chat"})

    def test_scope_notes_only(self) -> None:
        recaller = Recaller(lambda: self.notes, lambda: self.chats)
        hits = recaller.search("chai", scope="notes")
        self.assertEqual([h.document.kind for h in hits], ["note"])

    def test_scope_chats_only(self) -> None:
        recaller = Recaller(lambda: self.notes, lambda: self.chats)
        hits = recaller.search("chai", scope="chats")
        self.assertEqual([h.document.kind for h in hits], ["chat"])

    def test_without_chats_provider(self) -> None:
        recaller = Recaller(lambda: self.notes)
        self.assertFalse(recaller.has_chats)
        self.assertEqual([h.document.kind for h in recaller.search("chai", scope="chats")], [])

    def test_document_cap(self) -> None:
        many = [Document(kind="note", text=f"note {i}") for i in range(50)]
        recaller = Recaller(lambda: many, max_documents=10)
        self.assertEqual(len(recaller.documents()), 10)


class ConversationDocumentsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeSupabase()
        self.store = ConversationStore(self.fake)

    def test_documents_skip_tool_messages_and_empty(self) -> None:
        messages = [
            Message.user("chai peene chalna"),
            Message(role="tool", text="tool ka output", tool_name="web_fetch"),
            Message.assistant(""),
            Message.assistant("theek hai, kal chai"),
        ]
        for message in messages:
            if not message.ts:
                message.ts = days_ago(1)
        self.store.save(CHAT, messages, None, 5)

        documents = self.store.documents()
        self.assertEqual([d.role for d in documents], ["user", "assistant"])
        self.assertEqual(documents[0].text, "chai peene chalna")

    def test_missing_ts_falls_back_to_conversation_time(self) -> None:
        self.store.save(CHAT, [Message(role="user", text="purani baat")], None, 1)
        self.fake.tables["conversations"][0]["updated_at"] = "2026-12-01T10:00:00+00:00"
        documents = self.store.documents()
        self.assertEqual(documents[0].ts, "2026-12-01T10:00:00+00:00")

    def test_message_ts_round_trip(self) -> None:
        original = Message.user("timestamp wala message")
        self.store.save(CHAT, [original], None, 1)
        loaded = self.store.load(CHAT)
        self.assertEqual(loaded.messages[0].ts, original.ts)
        self.assertTrue(loaded.messages[0].ts)


class MemoryToolRecallTest(unittest.TestCase):
    def build(self, recaller=None):
        fake = FakeSupabase()
        memory = SupabaseMemory(fake)
        memory.append("chai pasand hai")
        tools = {tool.name: tool for tool in build_memory_tools(memory, recaller=recaller)}
        return tools

    def test_without_recaller_searches_notes_only(self) -> None:
        tools = self.build()
        result = tools["memory_search"].call({"query": "chai"})
        self.assertTrue(result.ok)
        self.assertIn("chai pasand hai", result.content)

    def test_with_recaller_includes_chats(self) -> None:
        notes = [Document(kind="note", text="chai pasand hai")]
        chats = [Document(kind="chat", role="user", text="chai kaise banate hain")]
        tools = self.build(Recaller(lambda: notes, lambda: chats))
        result = tools["memory_search"].call({"query": "chai"})
        self.assertIn("[note", result.content)
        self.assertIn("[user", result.content)

    def test_scope_filter_through_tool(self) -> None:
        notes = [Document(kind="note", text="chai pasand hai")]
        chats = [Document(kind="chat", role="user", text="chai kaise banate hain")]
        tools = self.build(Recaller(lambda: notes, lambda: chats))
        result = tools["memory_search"].call({"query": "chai", "scope": "chats"})
        self.assertIn("[user", result.content)
        self.assertNotIn("[note", result.content)

    def test_invalid_scope_falls_back_to_all(self) -> None:
        notes = [Document(kind="note", text="chai pasand hai")]
        tools = self.build(Recaller(lambda: notes))
        result = tools["memory_search"].call({"query": "chai", "scope": "nonsense"})
        self.assertIn("[note", result.content)


if __name__ == "__main__":
    unittest.main()

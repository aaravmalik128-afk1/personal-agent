"""Memory store tests: append, search, recent, persistence."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.memory import MemoryStore


class MemoryStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "MEMORY.md"
        self.store = MemoryStore(self.path)

    def test_file_created_with_title(self) -> None:
        self.assertTrue(self.path.exists())
        self.assertIn("Memory", self.path.read_text(encoding="utf-8"))

    def test_append_then_search(self) -> None:
        self.store.append("Aarav ko chai pasand hai, coffee nahi.", tags=["preference"])
        self.store.append("Veyra game ka next step: multiplayer test.", tags=["project"])
        hits = self.store.search("chai")
        self.assertEqual(len(hits), 1)
        self.assertIn("chai pasand", hits[0].text)
        self.assertEqual(hits[0].tags, ["preference"])

    def test_search_multi_word_scores_better(self) -> None:
        self.store.append("python ka error tha import me")
        self.store.append("python aur telegram dono kaam kar rahe hain, import theek hai")
        hits = self.store.search("python import")
        self.assertGreaterEqual(len(hits), 2)
        self.assertIn("import theek", hits[0].text)

    def test_search_no_match_returns_empty(self) -> None:
        self.store.append("kuch aur baat")
        self.assertEqual(self.store.search("zzzz-nothing-here"), [])

    def test_empty_query_returns_empty(self) -> None:
        self.store.append("kuch")
        self.assertEqual(self.store.search(""), [])
        self.assertEqual(self.store.search("a"), [])

    def test_empty_append_raises(self) -> None:
        with self.assertRaises(ValueError):
            self.store.append("   ")

    def test_recent_is_ordered(self) -> None:
        for i in range(3):
            self.store.append(f"entry number {i}")
        recent = self.store.recent(2)
        self.assertEqual(len(recent), 2)
        self.assertIn("entry number 2", recent[-1].text)
        self.assertIn("entry number 1", recent[0].text)

    def test_persists_across_instances(self) -> None:
        self.store.append("yaad rakhna: kal call hai 5 baje")
        fresh = MemoryStore(self.path)
        hits = fresh.search("call")
        self.assertEqual(len(hits), 1)
        self.assertIn("5 baje", hits[0].text)

    def test_multiline_entry_kept_together(self) -> None:
        self.store.append("line one\nline two")
        entries = MemoryStore(self.path).entries()
        self.assertEqual(len(entries), 1)
        self.assertIn("line two", entries[0].text)

    def test_render_recent_is_short(self) -> None:
        self.store.append("x" * 900)
        rendered = self.store.render_recent(1, max_chars=200)
        self.assertLessEqual(len(rendered), 200)

    def test_stats(self) -> None:
        self.store.append("one")
        self.store.append("two")
        stats = self.store.stats()
        self.assertEqual(stats["entries"], 2)
        self.assertGreater(stats["chars"], 0)


if __name__ == "__main__":
    unittest.main()

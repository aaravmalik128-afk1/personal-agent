"""Tool tests: dispatch, validation, workspace sandbox, confirmation policy."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.memory import MemoryStore
from agent.tools import build_default_registry
from agent.tools.base import (
    SIDE_EFFECT_LOCAL_WRITE,
    SIDE_EFFECT_MONEY,
    SIDE_EFFECT_OUTBOUND,
    SIDE_EFFECT_READ,
    Tool,
    ToolRegistry,
    ToolResult,
)
from agent.tools.webfetch import html_to_text, is_public_url


class ToolRegistryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "workspace"
        self.root.mkdir()
        self.memory = MemoryStore(Path(self.tmp.name) / "MEMORY.md")
        self.registry = build_default_registry(self.root, self.memory)

    # ------------------------------------------------------------- dispatch
    def test_unknown_tool_is_error_not_crash(self) -> None:
        result = self.registry.dispatch("does_not_exist", {})
        self.assertFalse(result.ok)
        self.assertIn("does_not_exist", result.error or "")

    def test_specs_have_name_and_object_params(self) -> None:
        specs = self.registry.specs()
        self.assertGreaterEqual(len(specs), 6)
        for spec in specs:
            self.assertTrue(spec["name"])
            self.assertEqual(spec["parameters"]["type"], "object")
            self.assertTrue(spec["description"])

    def test_missing_required_arg(self) -> None:
        result = self.registry.dispatch("file_read", {})
        self.assertFalse(result.ok)
        self.assertIn("path", result.error or "")

    def test_handler_crash_becomes_error_result(self) -> None:
        def boom(_args: dict) -> ToolResult:
            raise RuntimeError("boom")

        registry = ToolRegistry.from_tools(
            [Tool(name="boom", description="d", parameters={"type": "object", "properties": {}}, handler=boom)]
        )
        result = registry.dispatch("boom", {})
        self.assertFalse(result.ok)
        self.assertIn("boom", result.error or "")

    # -------------------------------------------------------------- files
    def test_file_write_read_roundtrip(self) -> None:
        written = self.registry.dispatch("file_write", {"path": "notes/a.txt", "content": "namaste"})
        self.assertTrue(written.ok, written.error)
        read = self.registry.dispatch("file_read", {"path": "notes/a.txt"})
        self.assertTrue(read.ok, read.error)
        self.assertIn("namaste", read.content)
        self.assertTrue((self.root / "notes" / "a.txt").exists())

    def test_file_read_missing(self) -> None:
        result = self.registry.dispatch("file_read", {"path": "nope.txt"})
        self.assertFalse(result.ok)
        self.assertIn("nahi mili", result.error or "")

    def test_file_write_outside_workspace_blocked(self) -> None:
        for bad in ("../escape.txt", "/etc/passwd", "sub/../../escape.txt"):
            result = self.registry.dispatch("file_write", {"path": bad, "content": "x"})
            self.assertFalse(result.ok, f"{bad} block hona chahiye tha")
            self.assertIn("bahar", result.error or "")
        self.assertFalse((Path(self.tmp.name) / "escape.txt").exists())

    def test_file_list(self) -> None:
        self.registry.dispatch("file_write", {"path": "a.txt", "content": "1"})
        self.registry.dispatch("file_write", {"path": "b.txt", "content": "2"})
        result = self.registry.dispatch("file_list", {"path": "."})
        self.assertTrue(result.ok, result.error)
        self.assertIn("a.txt", result.content)
        self.assertIn("b.txt", result.content)

    # ------------------------------------------------------------- memory
    def test_memory_tools(self) -> None:
        saved = self.registry.dispatch("memory_append", {"text": "kal exam hai", "tags": "exam"})
        self.assertTrue(saved.ok, saved.error)
        found = self.registry.dispatch("memory_search", {"query": "exam"})
        self.assertTrue(found.ok, found.error)
        self.assertIn("kal exam hai", found.content)
        recent = self.registry.dispatch("memory_recent", {"limit": 5})
        self.assertIn("kal exam hai", recent.content)

    def test_memory_search_miss(self) -> None:
        result = self.registry.dispatch("memory_search", {"query": "qqqqqq"})
        self.assertTrue(result.ok)
        self.assertIn("nahi mila", result.content)

    # --------------------------------------------------------- confirmation
    def test_read_tools_need_no_confirmation(self) -> None:
        self.assertFalse(self.registry.requires_confirmation("file_read"))
        self.assertFalse(self.registry.requires_confirmation("web_fetch"))

    def test_outbound_and_money_always_need_confirmation(self) -> None:
        def noop(_args: dict) -> ToolResult:
            return ToolResult.success("ok")

        registry = ToolRegistry.from_tools(
            [
                Tool(name="send_msg", description="d", parameters={"type": "object", "properties": {}}, handler=noop, side_effects=SIDE_EFFECT_OUTBOUND),
                Tool(name="pay_upi", description="d", parameters={"type": "object", "properties": {}}, handler=noop, side_effects=SIDE_EFFECT_MONEY),
                Tool(name="note", description="d", parameters={"type": "object", "properties": {}}, handler=noop, side_effects=SIDE_EFFECT_READ),
                Tool(name="save", description="d", parameters={"type": "object", "properties": {}}, handler=noop, side_effects=SIDE_EFFECT_LOCAL_WRITE),
            ]
        )
        self.assertTrue(registry.requires_confirmation("send_msg"))
        self.assertTrue(registry.requires_confirmation("pay_upi"))
        self.assertFalse(registry.requires_confirmation("note"))
        self.assertFalse(registry.requires_confirmation("save"))

    def test_extra_confirm_tools_from_config(self) -> None:
        registry = build_default_registry(self.root, self.memory, extra_confirm=["browser_research"])
        self.assertTrue(registry.requires_confirmation("browser_research"))
        self.assertFalse(registry.requires_confirmation("web_fetch"))

    def test_bad_side_effect_rejected(self) -> None:
        with self.assertRaises(Exception):
            Tool(name="x", description="d", parameters={"type": "object", "properties": {}}, handler=lambda a: ToolResult.success(""), side_effects="whatever")


class WebFetchGuardTest(unittest.TestCase):
    def test_allowed(self) -> None:
        self.assertTrue(is_public_url("https://example.com/page")[0])
        self.assertTrue(is_public_url("http://news.ycombinator.com")[0])

    def test_blocked(self) -> None:
        for url in (
            "file:///etc/passwd",
            "http://localhost:8000/",
            "http://127.0.0.1/",
            "http://10.1.2.3/",
            "http://192.168.1.1/",
            "http://169.254.169.254/latest/meta-data/",
            "ftp://example.com",
            "example.com",
        ):
            ok, _reason = is_public_url(url)
            self.assertFalse(ok, f"{url} block hona chahiye tha")

    def test_html_to_text_drops_scripts_and_styles(self) -> None:
        raw = "<html><head><style>body{color:red}</style></head><body><p>Hello bhai</p><script>evil()</script></body></html>"
        text = html_to_text(raw)
        self.assertIn("Hello bhai", text)
        self.assertNotIn("evil()", text)
        self.assertNotIn("color:red", text)


if __name__ == "__main__":
    unittest.main()

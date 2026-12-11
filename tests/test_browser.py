"""Browser tool tests: hard timeout, worker protocol, SSRF guard - bina browser."""

from __future__ import annotations

import json
import subprocess
import unittest
from unittest import mock

from agent.tools import browser
from agent.tools.browser_worker import clean_text


class FakeProc:
    def __init__(self, stdout: str = "", stderr: str = "", pid: int = 4321, timeout_once: bool = False):
        self.stdout = stdout
        self.stderr = stderr
        self.pid = pid
        self.returncode = 0
        self._timeout_once = timeout_once
        self.communicate_calls = 0

    def communicate(self, timeout=None):
        self.communicate_calls += 1
        if self._timeout_once and self.communicate_calls == 1:
            raise subprocess.TimeoutExpired(cmd="worker", timeout=timeout)
        return self.stdout, self.stderr


def payload(**kwargs) -> str:
    return json.dumps(kwargs)


class CleanTextTest(unittest.TestCase):
    def test_trims_and_caps(self) -> None:
        text = "  hello  \n\n  world  \n" + ("x" * 500)
        out = clean_text("Title", "https://example.com", text, max_chars=50)
        self.assertTrue(out.startswith("[Title]\nhttps://example.com\n"))
        self.assertIn("kata hua", out)
        self.assertNotIn("  \n", out)

    def test_short_text_not_marked_truncated(self) -> None:
        out = clean_text("T", "https://e.com", "short body", max_chars=1000)
        self.assertIn("short body", out)
        self.assertNotIn("kata hua", out)


class ResearchTest(unittest.TestCase):
    def test_private_url_blocked_before_browser(self) -> None:
        with mock.patch.object(browser, "playwright_available", return_value=True):
            result = browser.research("http://127.0.0.1/admin")
        self.assertFalse(result.ok)
        self.assertIn("allowed nahi", result.error or "")

    def test_missing_playwright_gives_install_hint(self) -> None:
        with mock.patch.object(browser, "playwright_available", return_value=False):
            result = browser.research("https://example.com")
        self.assertFalse(result.ok)
        self.assertIn("Playwright install nahi hai", result.error or "")

    def test_success_returns_content(self) -> None:
        proc = FakeProc(stdout=payload(ok=True, content="[T]\nhttps://e.com\nbody", title="T"))
        with mock.patch.object(browser, "playwright_available", return_value=True), \
             mock.patch.object(browser.subprocess, "Popen", return_value=proc):
            result = browser.research("https://example.com")
        self.assertTrue(result.ok, result.error)
        self.assertIn("body", result.content)

    def test_hard_timeout_kills_the_group(self) -> None:
        proc = FakeProc(timeout_once=True)
        with mock.patch.object(browser, "playwright_available", return_value=True), \
             mock.patch.object(browser.subprocess, "Popen", return_value=proc), \
             mock.patch.object(browser, "_kill_group") as killer:
            result = browser.research("https://example.com", hard_timeout=7)
        self.assertFalse(result.ok)
        self.assertIn("7s", result.error or "")
        killer.assert_called_once_with(proc.pid)

    def test_worker_error_is_reported(self) -> None:
        proc = FakeProc(stdout=payload(ok=False, error="TimeoutError: boom"))
        with mock.patch.object(browser, "playwright_available", return_value=True), \
             mock.patch.object(browser.subprocess, "Popen", return_value=proc):
            result = browser.research("https://example.com")
        self.assertFalse(result.ok)
        self.assertIn("boom", result.error or "")

    def test_worker_playwright_missing_maps_to_hint(self) -> None:
        proc = FakeProc(stdout=payload(ok=False, error="playwright_missing"))
        with mock.patch.object(browser, "playwright_available", return_value=True), \
             mock.patch.object(browser.subprocess, "Popen", return_value=proc):
            result = browser.research("https://example.com")
        self.assertIn("Playwright install nahi hai", result.error or "")

    def test_no_json_output_is_reported(self) -> None:
        proc = FakeProc(stdout="", stderr="Traceback: something\nlast line here")
        with mock.patch.object(browser, "playwright_available", return_value=True), \
             mock.patch.object(browser.subprocess, "Popen", return_value=proc):
            result = browser.research("https://example.com")
        self.assertFalse(result.ok)
        self.assertIn("JSON nahi diya", result.error or "")


class BuildToolsTest(unittest.TestCase):
    def test_timeout_from_env_and_description_mentions_it(self) -> None:
        with mock.patch.dict("os.environ", {"BROWSER_TIMEOUT": "45"}):
            tools = browser.build_browser_tools()
        self.assertEqual(len(tools), 1)
        self.assertIn("45s", tools[0].description)

    def test_explicit_timeout_wins(self) -> None:
        with mock.patch.dict("os.environ", {"BROWSER_TIMEOUT": "45"}):
            tools = browser.build_browser_tools(hard_timeout=20)
        self.assertIn("20s", tools[0].description)

    def test_tool_is_network_side_effect_and_ungated(self) -> None:
        tool = browser.build_browser_tools()[0]
        self.assertEqual(tool.side_effects, "network")


if __name__ == "__main__":
    unittest.main()

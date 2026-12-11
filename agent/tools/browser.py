"""browser_research: headless browser se page ka text (JS wale pages ke liye).

Playwright optional hai. Do safety cheezein:

1. **Hard timeout.** Kaam ek alag process me hota hai (`browser_worker`). Time
   poora hone par poora process group kill ho jaata hai - atka hua page job ko
   nahi kha sakta.
2. **SSRF guard.** Sirf http/https aur public host (web_fetch wala hi check).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys

from .base import SIDE_EFFECT_NETWORK, Tool, ToolResult
from .webfetch import is_public_url

INSTALL_HINT = (
    "Playwright install nahi hai. Chalane ke liye: "
    "`pip install playwright` phir `playwright install --with-deps chromium`. "
    "Ya phir simple pages ke liye `web_fetch` tool use karo."
)

WORKER_MODULE = "agent.tools.browser_worker"
DEFAULT_HARD_TIMEOUT = 60   # poora worker isse zyada nahi chalega
MAX_HARD_TIMEOUT = 120
DEFAULT_PAGE_TIMEOUT_MS = 20000


def playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:  # noqa: BLE001 - koi bhi import error = available nahi
        return False
    return True


def _kill_group(pid: int) -> None:
    """Worker + uske Chromium bachche, sab band."""
    try:
        os.killpg(os.getpgid(pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _last_json_line(text: str) -> dict | None:
    for line in reversed((text or "").strip().splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                return data
    return None


def research(
    url: str,
    max_chars: int = 6000,
    hard_timeout: int | None = None,
    page_timeout_ms: int = DEFAULT_PAGE_TIMEOUT_MS,
) -> ToolResult:
    ok, reason = is_public_url(url)
    if not ok:
        return ToolResult.failure(f"{url}: {reason}")
    if not playwright_available():
        return ToolResult.failure(INSTALL_HINT)

    budget = hard_timeout or DEFAULT_HARD_TIMEOUT
    budget = max(5, min(int(budget), MAX_HARD_TIMEOUT))
    command = [sys.executable, "-m", WORKER_MODULE, url, str(int(max_chars)), str(int(page_timeout_ms))]

    try:
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError as exc:
        return ToolResult.failure(f"browser worker start nahi hua: {exc}")

    try:
        stdout, stderr = proc.communicate(timeout=budget)
    except subprocess.TimeoutExpired:
        _kill_group(proc.pid)
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:  # pragma: no cover - bahut hi rare
            pass
        return ToolResult.failure(
            f"{url}: page ne {budget}s me jawab nahi diya - browser band kar diya. "
            "Chhota page try karo ya web_fetch use karo."
        )

    payload = _last_json_line(stdout)
    if payload is None:
        detail = (stderr or stdout or "").strip().splitlines()
        tail = detail[-1][:200] if detail else "no output"
        return ToolResult.failure(f"browser worker ne JSON nahi diya: {tail}")
    if not payload.get("ok"):
        error = str(payload.get("error") or "unknown")
        if error == "playwright_missing":
            return ToolResult.failure(INSTALL_HINT)
        return ToolResult.failure(f"browser fail hua: {error}")
    return ToolResult.success(str(payload.get("content") or ""))


def build_browser_tools(hard_timeout: int | None = None) -> list[Tool]:
    if hard_timeout is None:
        raw = os.environ.get("BROWSER_TIMEOUT", "").strip()
        hard_timeout = int(raw) if raw.isdigit() else DEFAULT_HARD_TIMEOUT

    def browser_research(args: dict) -> ToolResult:
        max_chars = int(args.get("max_chars") or 6000)
        max_chars = max(500, min(max_chars, 20000))
        return research(args.get("url", ""), max_chars=max_chars, hard_timeout=hard_timeout)

    return [
        Tool(
            name="browser_research",
            description=(
                "Headless Chromium se page khol ke uska dikhne wala text laao. "
                "JS-heavy pages ke liye - dheema hai (10-40 second). "
                f"Atka to {hard_timeout}s me khud band ho jaata hai. "
                "Playwright na ho to error bata deta hai."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "http:// ya https:// URL"},
                    "max_chars": {"type": "integer", "description": "default 6000"},
                },
                "required": ["url"],
            },
            handler=browser_research,
            side_effects=SIDE_EFFECT_NETWORK,
        )
    ]

"""browser_research: headless browser se page ka text (JS wale pages ke liye).

Playwright optional hai. Install nahi hai to tool saaf-saaf bata deta hai ki
kaise install karna hai - bot crash nahi hota, aur `web_fetch` kaam karta
rahega.
"""

from __future__ import annotations

from .base import SIDE_EFFECT_NETWORK, Tool, ToolResult
from .webfetch import is_public_url

INSTALL_HINT = (
    "Playwright install nahi hai. Chalane ke liye: "
    "`pip install playwright` phir `playwright install --with-deps chromium`. "
    "Ya phir simple pages ke liye `web_fetch` tool use karo."
)


def playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:  # noqa: BLE001 - koi bhi import error = available nahi
        return False
    return True


def research(url: str, max_chars: int = 6000, timeout_ms: int = 30000) -> ToolResult:
    ok, reason = is_public_url(url)
    if not ok:
        return ToolResult.failure(f"{url}: {reason}")
    if not playwright_available():
        return ToolResult.failure(INSTALL_HINT)
    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001
        return ToolResult.failure(INSTALL_HINT)

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
                page.wait_for_timeout(1200)
                title = page.title()
                text = page.inner_text("body")
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001 - browser fail ho sakta hai
        return ToolResult.failure(f"browser fail hua: {type(exc).__name__}: {exc}")

    text = "\n".join(line.strip() for line in (text or "").splitlines() if line.strip())
    if not text:
        return ToolResult.failure(f"{url}: page se koi text nahi mila")
    truncated = len(text) > max_chars
    body = text[:max_chars]
    suffix = f"\n\n...(kata hua, total {len(text)} chars)" if truncated else ""
    return ToolResult.success(f"[{title or url}]\n{url}\n{body}{suffix}")


def build_browser_tools() -> list[Tool]:
    def browser_research(args: dict) -> ToolResult:
        max_chars = int(args.get("max_chars") or 6000)
        max_chars = max(500, min(max_chars, 20000))
        return research(args.get("url", ""), max_chars=max_chars)

    return [
        Tool(
            name="browser_research",
            description=(
                "Headless Chromium se page khol ke uska dikhne wala text laao. "
                "JS-heavy pages ke liye. Playwright na ho to error bata deta hai."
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

"""Browser worker: alag process me ek page kholta hai aur text nikaalta hai.

Ise alag process me kyun chalate hain? Kyunki headless browser kabhi bhi hang
ho sakta hai (bad page, infinite script, network stall). Parent process ise
hard timeout ke saath chalata hai aur time par poora process group kill kar
deta hai - isliye ek atka hua page 10-minute job ko nahi kha sakta.

Ye file seedha chalti hai:

    python -m agent.tools.browser_worker <url> <max_chars> <timeout_ms>

stdout pe sirf ek JSON line aati hai.
"""

from __future__ import annotations

import json
import sys
from typing import Sequence

MAX_TEXT_CHARS = 20000
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36 personal-agent/0.3"
)


def clean_text(title: str, url: str, text: str, max_chars: int = 6000) -> str:
    """Page ke text ko saaf karo aur cap karo. Pure function - test isi ko karta hai."""
    lines = [line.strip() for line in (text or "").splitlines()]
    body = "\n".join(line for line in lines if line)
    body = body[:max_chars]
    truncated = len(text or "") > max_chars
    suffix = f"\n\n...(kata hua, total {len(text or '')} chars)" if truncated else ""
    return f"[{title or url}]\n{url}\n{body}{suffix}"


def emit(payload: dict) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 1:
        emit({"ok": False, "error": "usage: browser_worker <url> [max_chars] [timeout_ms]"})
        return 2
    url = args[0]
    max_chars = int(args[1]) if len(args) > 1 else 6000
    max_chars = max(500, min(max_chars, MAX_TEXT_CHARS))
    timeout_ms = int(args[2]) if len(args) > 2 else 20000
    timeout_ms = max(2000, min(timeout_ms, 60000))

    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001 - install nahi hai
        emit({"ok": False, "error": "playwright_missing"})
        return 3

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
            )
            try:
                page = browser.new_page(
                    viewport={"width": 1280, "height": 900}, user_agent=USER_AGENT
                )
                page.set_default_timeout(timeout_ms)
                page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
                page.wait_for_timeout(min(1500, timeout_ms // 4))
                title = page.title()
                text = page.inner_text("body")
            finally:
                browser.close()
    except Exception as exc:  # noqa: BLE001 - browser bahut tarah se fail hota hai
        emit({"ok": False, "error": f"{type(exc).__name__}: {exc}"[:500]})
        return 1

    if not (text or "").strip():
        emit({"ok": False, "error": "page se koi text nahi mila"})
        return 1

    emit({"ok": True, "title": title, "url": url, "content": clean_text(title, url, text, max_chars)})
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

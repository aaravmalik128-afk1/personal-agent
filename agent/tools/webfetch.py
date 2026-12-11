"""web_fetch: ek public page ka text laao (GET, koi login nahi).

HTML se script/style hata ke plain text banate hain - bs4 jaisi library ke
bina, taaki dependencies zero rahein.
"""

from __future__ import annotations

import html
import ipaddress
import re
import urllib.error
import urllib.parse
import urllib.request

from .base import SIDE_EFFECT_NETWORK, Tool, ToolResult

USER_AGENT = "Mozilla/5.0 (compatible; personal-agent/0.1; +self-hosted)"
MAX_BYTES = 1_000_000
DEFAULT_CHARS = 6000

SCRIPT_RE = re.compile(r"<(script|style|noscript|svg|template)\b[^>]*>.*?</\1>", re.I | re.S)
COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
TAG_RE = re.compile(r"<[^>]+>")
BLOCK_RE = re.compile(r"</?(p|div|br|li|tr|h[1-6]|section|article|header|footer)\b[^>]*>", re.I)
SPACE_RE = re.compile(r"[ \t\x0b\f\r]+")
BLANK_RE = re.compile(r"\n{3,}")


class UrlNotAllowed(ValueError):
    pass


def is_public_url(url: str) -> tuple[bool, str]:
    """Sirf http(s) aur public host. localhost/private IP block (SSRF guard)."""
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return False, "URL padha nahi ja saka"
    if parsed.scheme not in ("http", "https"):
        return False, "sirf http:// ya https:// chalega"
    host = (parsed.hostname or "").strip().lower()
    if not host:
        return False, "URL me host nahi hai"
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return False, "localhost allowed nahi hai"
    if "." not in host:
        return False, "host public nahi lagta"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True, ""
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return False, "private/loopback IP allowed nahi hai"
    return True, ""


def html_to_text(raw: str) -> str:
    text = SCRIPT_RE.sub(" ", raw)
    text = COMMENT_RE.sub(" ", text)
    text = BLOCK_RE.sub("\n", text)
    text = TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = SPACE_RE.sub(" ", text)
    lines = [line.strip() for line in text.splitlines()]
    text = "\n".join(lines)
    return BLANK_RE.sub("\n\n", text).strip()


def fetch_text(url: str, max_chars: int = DEFAULT_CHARS, timeout: float = 15) -> ToolResult:
    ok, reason = is_public_url(url)
    if not ok:
        return ToolResult.failure(f"{url}: {reason}")
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,text/plain,*/*"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw_bytes = response.read(MAX_BYTES)
            content_type = (response.headers.get("Content-Type") or "").lower()
            final_url = response.geturl()
    except urllib.error.HTTPError as exc:
        return ToolResult.failure(f"{url} ne HTTP {exc.code} diya")
    except urllib.error.URLError as exc:
        return ToolResult.failure(f"{url} tak nahi pahunch paya: {exc.reason}")
    except (TimeoutError, OSError) as exc:
        return ToolResult.failure(f"{url} fetch nahi hua: {exc}")

    charset = "utf-8"
    match = re.search(r"charset=([\w\-]+)", content_type)
    if match:
        charset = match.group(1)
    try:
        raw = raw_bytes.decode(charset, "replace")
    except LookupError:
        raw = raw_bytes.decode("utf-8", "replace")

    if "html" in content_type or raw.lstrip().startswith("<"):
        text = html_to_text(raw)
    else:
        text = raw.strip()
    if not text:
        return ToolResult.failure(f"{url}: page me padhne layak text nahi mila")
    truncated = len(text) > max_chars
    body = text[:max_chars]
    suffix = f"\n\n...(kata hua, total {len(text)} chars)" if truncated else ""
    return ToolResult.success(f"[{final_url}]\n{body}{suffix}")


def build_web_tools() -> list[Tool]:
    def web_fetch(args: dict) -> ToolResult:
        max_chars = int(args.get("max_chars") or DEFAULT_CHARS)
        max_chars = max(500, min(max_chars, 20000))
        return fetch_text(args.get("url", ""), max_chars=max_chars)

    return [
        Tool(
            name="web_fetch",
            description=(
                "Ek public web page khol ke uska text laao. Sirf padhne ke liye, "
                "koi form nahi bharta, koi login nahi karta."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "url": {"type": "string", "description": "http:// ya https:// URL"},
                    "max_chars": {
                        "type": "integer",
                        "description": "kitne characters chahiye (default 6000)",
                    },
                },
                "required": ["url"],
            },
            handler=web_fetch,
            side_effects=SIDE_EFFECT_NETWORK,
        )
    ]

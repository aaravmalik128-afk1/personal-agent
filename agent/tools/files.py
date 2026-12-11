"""Workspace ke andar file padhna/likhna.

Har path workspace root ke andar resolve hota hai; bahar jaane ki koshish
(`../`, absolute path, symlink) reject ho jaati hai.
"""

from __future__ import annotations

from pathlib import Path

from .base import (
    SIDE_EFFECT_LOCAL_WRITE,
    SIDE_EFFECT_READ,
    Tool,
    ToolError,
    ToolResult,
)

MAX_READ_BYTES = 100_000
MAX_WRITE_CHARS = 200_000
MAX_LIST_ENTRIES = 200


def resolve_in_workspace(root: Path, raw: str) -> Path:
    """`raw` ko workspace root ke andar resolve karo, warna ToolError."""
    text = (raw or "").strip()
    if not text:
        raise ToolError("path khaali hai")
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    root_resolved = root.resolve()
    resolved = candidate.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise ToolError("workspace ke bahar ka path allowed nahi hai")
    return resolved


def _relative(root: Path, path: Path) -> str:
    try:
        return str(path.relative_to(root.resolve()))
    except ValueError:
        return str(path)


def build_file_tools(root: Path) -> list[Tool]:
    workspace = Path(root)

    def file_read(args: dict) -> ToolResult:
        path = resolve_in_workspace(workspace, args.get("path", ""))
        if not path.exists():
            return ToolResult.failure(f"file nahi mili: {_relative(workspace, path)}")
        if path.is_dir():
            return ToolResult.failure(f"ye folder hai, file nahi: {_relative(workspace, path)}")
        data = path.read_bytes()[:MAX_READ_BYTES]
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return ToolResult.failure("ye binary file lagti hai, padh nahi sakta")
        rel = _relative(workspace, path)
        return ToolResult.success(f"[{rel}]\n{text}")

    def file_write(args: dict) -> ToolResult:
        path = resolve_in_workspace(workspace, args.get("path", ""))
        content = args.get("content", "")
        if not isinstance(content, str):
            return ToolResult.failure("content string hona chahiye")
        if len(content) > MAX_WRITE_CHARS:
            return ToolResult.failure(f"content bahut bada hai (max {MAX_WRITE_CHARS} chars)")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        rel = _relative(workspace, path)
        return ToolResult.success(f"likh diya: {rel} ({len(content)} chars)")

    def file_list(args: dict) -> ToolResult:
        sub = (args.get("path") or ".").strip() or "."
        path = resolve_in_workspace(workspace, sub)
        if not path.exists():
            return ToolResult.failure(f"folder nahi mila: {sub}")
        if not path.is_dir():
            return ToolResult.failure(f"ye folder nahi hai: {sub}")
        rows = []
        for item in sorted(path.iterdir())[:MAX_LIST_ENTRIES]:
            if item.is_dir():
                rows.append(f"{item.name}/")
            else:
                try:
                    size = item.stat().st_size
                except OSError:
                    size = 0
                rows.append(f"{item.name} ({size} B)")
        header = f"[{_relative(workspace, path) or '.'}] {len(rows)} item"
        return ToolResult.success(header + ("\n" + "\n".join(rows) if rows else "\n(khaali)"))

    return [
        Tool(
            name="file_read",
            description="Workspace ke andar ek text file padho.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "workspace ke andar ka relative path"},
                },
                "required": ["path"],
            },
            handler=file_read,
            side_effects=SIDE_EFFECT_READ,
        ),
        Tool(
            name="file_write",
            description="Workspace ke andar ek text file likho (overwrite hota hai).",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "workspace ke andar ka relative path"},
                    "content": {"type": "string", "description": "poora file content"},
                },
                "required": ["path", "content"],
            },
            handler=file_write,
            side_effects=SIDE_EFFECT_LOCAL_WRITE,
        ),
        Tool(
            name="file_list",
            description="Workspace ke kisi folder ka content dekho.",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "folder path, default '.'"},
                },
                "required": [],
            },
            handler=file_list,
            side_effects=SIDE_EFFECT_READ,
        ),
    ]

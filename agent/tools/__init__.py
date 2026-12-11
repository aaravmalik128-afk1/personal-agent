"""Default tool set ek jagah se."""

from __future__ import annotations

from pathlib import Path

from ..memory import MemoryStore
from ..recall import Recaller
from .base import Tool, ToolRegistry
from .browser import build_browser_tools
from .files import build_file_tools
from .memory_tool import build_memory_tools
from .webfetch import build_web_tools


def build_default_registry(
    workspace: Path,
    memory: MemoryStore,
    extra_confirm: list[str] | None = None,
    recaller: Recaller | None = None,
) -> ToolRegistry:
    tools: list[Tool] = []
    tools.extend(build_web_tools())
    tools.extend(build_browser_tools())
    tools.extend(build_file_tools(workspace))
    tools.extend(build_memory_tools(memory, recaller=recaller))
    return ToolRegistry.from_tools(tools, extra_confirm=extra_confirm or ())


__all__ = [
    "Tool",
    "ToolRegistry",
    "build_default_registry",
    "build_web_tools",
    "build_browser_tools",
    "build_file_tools",
    "build_memory_tools",
]

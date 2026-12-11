"""Default tool set ek jagah se."""

from __future__ import annotations

from pathlib import Path

from ..memory import MemoryStore
from ..recall import Recaller
from ..store import TaskStore
from .base import Tool, ToolRegistry
from .browser import build_browser_tools
from .files import build_file_tools
from .memory_tool import build_memory_tools
from .task_tool import build_task_tools
from .webfetch import build_web_tools


def build_default_registry(
    workspace: Path,
    memory: MemoryStore,
    extra_confirm: list[str] | None = None,
    recaller: Recaller | None = None,
    tasks: TaskStore | None = None,
) -> ToolRegistry:
    tools: list[Tool] = []
    tools.extend(build_web_tools())
    tools.extend(build_browser_tools())
    tools.extend(build_file_tools(workspace))
    tools.extend(build_memory_tools(memory, recaller=recaller))
    registry = ToolRegistry.from_tools(tools, extra_confirm=extra_confirm or ())
    if tasks is not None:
        # chat id runtime se aata hai (registry.current_chat_id).
        for tool in build_task_tools(tasks, lambda: registry.current_chat_id):
            registry.tools[tool.name] = tool
    return registry


__all__ = [
    "Tool",
    "ToolRegistry",
    "build_default_registry",
    "build_web_tools",
    "build_browser_tools",
    "build_file_tools",
    "build_memory_tools",
    "build_task_tools",
]

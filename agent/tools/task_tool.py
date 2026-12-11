"""Task tools: lambe kaam ko chhote steps me tod ke queue me daalo.

`task_create` ek plan likhta hai. Har 5-minute run (poll) ek step uthata hai,
isliye ek task kai runs me poora hota hai aur beech me progress message aata
rehta hai. Har step wahi tools, wahi permission tiers, wahi safety gate use
karta hai - koi alag raasta nahi.
"""

from __future__ import annotations

from typing import Callable

from ..store import MAX_TASK_STEPS, TASKS_TABLE, TaskStore
from .base import SIDE_EFFECT_LOCAL_WRITE, SIDE_EFFECT_READ, Tool, ToolResult


def build_task_tools(store: TaskStore, chat_provider: Callable[[], int]) -> list[Tool]:
    def task_create(args: dict) -> ToolResult:
        goal = str(args.get("goal") or "").strip()
        raw_steps = args.get("steps") or []
        if not isinstance(raw_steps, list):
            return ToolResult.failure("steps ek list honi chahiye (har item ek line)")
        steps = [str(s) for s in raw_steps if str(s).strip()]
        chat_id = int(chat_provider() or 0)
        if chat_id <= 0:
            return ToolResult.failure("chat id nahi mila - task save nahi kar sakta")
        try:
            task = store.create(chat_id, goal, steps)
        except ValueError as exc:
            return ToolResult.failure(f"task_create: {exc}")
        return ToolResult.success(
            f"Task #{task.id} queue me daal diya: {len(task.steps)} steps. "
            "Har run ek step karega aur aapko progress bhejta rahega."
        )

    def task_status(args: dict) -> ToolResult:
        limit = int(args.get("limit") or 3)
        limit = max(1, min(limit, 10))
        rows = store.client.select(
            TASKS_TABLE,
            {"select": "*", "order": "id.desc", "limit": str(limit)},
        )
        if not rows:
            return ToolResult.success("Koi task nahi hai.")
        lines = []
        for row in rows:
            task = store._from_row(row)
            done = min(task.cursor, len(task.steps))
            lines.append(
                f"#{task.id} [{task.status}] {done}/{len(task.steps)} - {task.goal[:80]}"
            )
        return ToolResult.success("\n".join(lines))

    return [
        Tool(
            name="task_create",
            description=(
                "Lambe kaam ko chhote steps me todo aur queue me daalo. Har 5 minute "
                f"me ek step chalta hai (max {MAX_TASK_STEPS} steps). Tab use karo jab "
                "kaam ek hi jawab me poora na ho."
            ),
            parameters={
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "description": "aakhir me kya chahiye"},
                    "steps": {
                        "type": "array",
                        "description": "steps ki list, har step ek chhota kaam",
                    },
                },
                "required": ["goal", "steps"],
            },
            handler=task_create,
            side_effects=SIDE_EFFECT_LOCAL_WRITE,
        ),
        Tool(
            name="task_status",
            description="Aakhri tasks aur unka progress dekho.",
            parameters={
                "type": "object",
                "properties": {"limit": {"type": "integer", "description": "default 3"}},
                "required": [],
            },
            handler=task_status,
            side_effects=SIDE_EFFECT_READ,
        ),
    ]

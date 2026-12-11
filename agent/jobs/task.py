"""Ek task ka ek step - poll run ke aakhir me chalta hai.

Isliye lambe kaam kai Actions runs me fail ho jaate hain? Nahi hote: har run ek
step karta hai, state Supabase me rehti hai, aur user ko har step pe ek line ka
progress message jaata hai. Job ka 10-minute limit kabhi nahi aata paas.
"""

from __future__ import annotations

import logging
from typing import Any

from ..logs import log_event
from ..models.base import ModelError
from ..store import TASK_STATUS_DONE, Task, TaskStore
from ..telegram import TelegramError, split_message
from .turn import JobContext

PROGRESS_PREVIEW = 120


def build_step_prompt(task: Task) -> str:
    """Model ko sirf ek step ka kaam dena hai, poora task nahi."""
    lines = [f"[TASK #{task.id}] Goal: {task.goal}", ""]
    if task.results:
        lines.append("Pehle ke steps ka result:")
        for item in task.results:
            step_no = item.get("step")
            text = " ".join(str(item.get("text") or "").split())[:300]
            lines.append(f"  {step_no}. {text}")
        lines.append("")
    lines.append(f"Ab sirf ye step karo (step {task.cursor + 1}/{len(task.steps)}): {task.current_step}")
    lines.append(
        "Sirf is step ka kaam karo. Poora task nahi, aur agle steps nahi. "
        "Chhota sa result likho, kyunki wahi agle step ko context milega."
    )
    return "\n".join(lines)


def _send(ctx: JobContext, chat_id: int, text: str) -> None:
    for chunk in split_message(text) or ["(khaali)"]:
        try:
            ctx.telegram.send_message(chat_id, chunk)
        except TelegramError as exc:
            log_event(ctx.logger, "send_failed", error=str(exc))
            return


def run_one_task(ctx: JobContext) -> str:
    """Sabse purana pending task ka ek step chalao. Status string return karta hai."""
    store = TaskStore(ctx.supabase)
    task = store.next_runnable()
    if task is None:
        return "none"

    if ctx.effective_policy().tier(task.chat_id) == "stranger":
        store.fail(task, "chat is not allowed any more")
        log_event(ctx.logger, "task_blocked", task_id=task.id, chat_id=task.chat_id)
        return "blocked"

    if task.current_step is None:
        store.save_progress(task, "", status=TASK_STATUS_DONE)
        return "finished"

    prompt = build_step_prompt(task)
    try:
        reply = ctx.runtime.handle_user_message(task.chat_id, prompt)
    except ModelError as exc:
        store.fail(task, str(exc))
        log_event(ctx.logger, "task_model_error", task_id=task.id, error=str(exc))
        _send(ctx, task.chat_id, f"Task #{task.id} ruk gaya: model error ({exc}).")
        return "model-error"

    store.save_progress(task, reply.text)
    log_event(
        ctx.logger,
        "task_step",
        task_id=task.id,
        step=task.cursor,
        steps=len(task.steps),
        status=task.status,
    )

    if task.status == TASK_STATUS_DONE:
        _send(
            ctx,
            task.chat_id,
            f"Task #{task.id} poora ho gaya.\nGoal: {task.goal}\n\n{reply.text}",
        )
        return "done"

    preview = " ".join((reply.text or "").split())[:PROGRESS_PREVIEW]
    _send(
        ctx,
        task.chat_id,
        f"Task #{task.id}: step {task.cursor}/{len(task.steps)} done.\n{preview}",
    )
    return "step"


def run_tasks(ctx: JobContext, limit: int = 1) -> list[str]:
    statuses: list[str] = []
    for _ in range(max(1, limit)):
        status = run_one_task(ctx)
        statuses.append(status)
        if status in {"none", "blocked", "model-error"}:
            break
    return statuses


def describe(task: Task) -> dict[str, Any]:  # pragma: no cover - debugging helper
    return {"id": task.id, "status": task.status, "cursor": task.cursor, "steps": len(task.steps)}


__all__ = ["build_step_prompt", "run_one_task", "run_tasks", "describe"]

_ = logging  # keep import used for type checkers

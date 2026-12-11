"""Task queue tests: ek run = ek step, progress messages, failures."""

from __future__ import annotations

import logging
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.config import Config
from agent.jobs import poll as poll_job
from agent.jobs import task as task_job
from agent.jobs import turn as job
from agent.models.base import ModelError, ModelReply
from agent.models.mock import MockProvider
from agent.runtime import AgentRuntime
from agent.store import (
    TASK_STATUS_DONE,
    TASK_STATUS_FAILED,
    ConversationStore,
    SupabaseMemory,
    TaskStore,
)
from agent.tools import build_default_registry
from tests.helpers import FakeSupabase, FakeTelegram

CHAT = 424242


class BoomProvider:
    name = "boom"

    def complete(self, *_args, **_kwargs):
        raise ModelError("quota khatam")


class TaskTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.fake = FakeSupabase()
        self.store = TaskStore(self.fake)

    def make_ctx(self, script=None, provider=None, telegram=None):
        config = Config.from_mapping(
            {
                "MODEL_PROVIDER": "mock",
                "TELEGRAM_BOT_TOKEN": "t",
                "TELEGRAM_ALLOWED_CHAT_IDS": str(CHAT),
                "WORKSPACE_DIR": str(self.root / "workspace"),
            },
            base_dir=self.root,
        )
        config.prepare()
        memory = SupabaseMemory(self.fake)
        provider = provider or MockProvider(script or [])
        registry = build_default_registry(
            config.workspace_dir,
            memory,  # type: ignore[arg-type]
            tasks=self.store,
        )
        runtime = AgentRuntime(
            provider=provider,
            registry=registry,
            memory=memory,  # type: ignore[arg-type]
            max_steps=3,
        )
        ctx = job.JobContext(
            config=config,
            supabase=self.fake,
            conversations=ConversationStore(self.fake),
            memory=memory,
            telegram=telegram or FakeTelegram(),
            runtime=runtime,
            logger=logging.getLogger("test.task"),
        )
        return ctx, provider


class TaskStoreTest(TaskTestBase):
    def test_create_and_next(self) -> None:
        task = self.store.create(CHAT, "report banao", ["research", "likho", "bhejo"])
        self.assertEqual(task.cursor, 0)
        self.assertEqual(task.status, "pending")
        nxt = self.store.next_runnable()
        self.assertIsNotNone(nxt)
        self.assertEqual(nxt.id, task.id)
        self.assertEqual(nxt.current_step, "research")

    def test_validation(self) -> None:
        with self.assertRaises(ValueError):
            self.store.create(CHAT, "", ["x"])
        with self.assertRaises(ValueError):
            self.store.create(CHAT, "goal", [])

    def test_step_cap(self) -> None:
        task = self.store.create(CHAT, "goal", [f"step {i}" for i in range(30)])
        self.assertEqual(len(task.steps), 12)

    def test_progress_and_finish(self) -> None:
        task = self.store.create(CHAT, "goal", ["a", "b"])
        task = self.store.save_progress(task, "pehla result")
        self.assertEqual(task.cursor, 1)
        self.assertEqual(task.status, "pending")
        self.assertEqual(task.results[0]["step"], 1)
        task = self.store.save_progress(task, "doosra result")
        self.assertEqual(task.status, TASK_STATUS_DONE)
        self.assertIsNone(self.store.next_runnable())

    def test_fail_removes_from_queue(self) -> None:
        task = self.store.create(CHAT, "goal", ["a"])
        self.store.fail(task, "boom")
        row = self.fake.tables["tasks"][0]
        self.assertEqual(row["status"], TASK_STATUS_FAILED)
        self.assertIsNone(self.store.next_runnable())


class RunOneTaskTest(TaskTestBase):
    def test_one_step_per_run_then_done(self) -> None:
        ctx, provider = self.make_ctx([ModelReply(text="step 1 ka result"), ModelReply(text="step 2 ka result")])
        self.store.create(CHAT, "do kaam", ["pehla", "doosra"])

        status = task_job.run_one_task(ctx)
        self.assertEqual(status, "step")
        self.assertIn("step 1/2 done", ctx.telegram.last_text)
        self.assertIn("step 1 ka result", ctx.telegram.last_text)

        status = task_job.run_one_task(ctx)
        self.assertEqual(status, "done")
        self.assertIn("poora ho gaya", ctx.telegram.last_text)
        self.assertIsNone(self.store.next_runnable())

    def test_prompt_contains_goal_and_previous_results(self) -> None:
        ctx, provider = self.make_ctx([ModelReply(text="pehla"), ModelReply(text="doosra")])
        self.store.create(CHAT, "bada goal", ["step A", "step B"])

        task_job.run_one_task(ctx)
        first_prompt = [m for m in provider.calls[-1]["messages"] if m.role == "user"][-1].text
        self.assertIn("bada goal", first_prompt)
        self.assertIn("step A", first_prompt)
        self.assertNotIn("step B", first_prompt, "ek step ka prompt agla step nahi dikhata")

        task_job.run_one_task(ctx)
        second_prompt = [m for m in provider.calls[-1]["messages"] if m.role == "user"][-1].text
        self.assertIn("step B", second_prompt)
        self.assertIn("pehla", second_prompt, "pehle step ka result agle step ko context milta hai")

    def test_model_error_marks_failed(self) -> None:
        ctx, _ = self.make_ctx(provider=BoomProvider())
        self.store.create(CHAT, "goal", ["a", "b"])
        status = task_job.run_one_task(ctx)
        self.assertEqual(status, "model-error")
        self.assertEqual(self.fake.tables["tasks"][0]["status"], TASK_STATUS_FAILED)
        self.assertIn("model error", ctx.telegram.last_text)

    def test_no_task_is_none(self) -> None:
        ctx, _ = self.make_ctx()
        self.assertEqual(task_job.run_one_task(ctx), "none")
        self.assertEqual(ctx.telegram.sent, [])

    def test_task_for_stranger_is_failed(self) -> None:
        ctx, _ = self.make_ctx()
        self.store.create(999, "goal", ["a"])
        self.assertEqual(task_job.run_one_task(ctx), "blocked")
        self.assertEqual(self.fake.tables["tasks"][0]["status"], TASK_STATUS_FAILED)


class TaskToolTest(TaskTestBase):
    def test_task_create_uses_current_chat(self) -> None:
        ctx, provider = self.make_ctx(
            [
                ModelReply(
                    text="",
                    tool_calls=[
                        {
                            "id": "c1",
                            "name": "task_create",
                            "arguments": {"goal": "report", "steps": ["a", "b"]},
                        }
                    ],
                ),
                ModelReply(text="Queue me daal diya."),
            ]
        )
        # MockProvider expects ModelReply objects; build the tool call properly
        from agent.models.base import ToolCall

        provider.script = [
            ModelReply(text="", tool_calls=[ToolCall(id="c1", name="task_create", arguments={"goal": "report", "steps": ["a", "b"]})]),
            ModelReply(text="Queue me daal diya."),
        ]
        ctx.runtime.handle_user_message(CHAT, "report chahiye, do steps me")
        rows = self.fake.tables["tasks"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["chat_id"], CHAT)
        self.assertEqual(rows[0]["steps"], ["a", "b"])

    def test_task_create_rejects_bad_steps(self) -> None:
        ctx, _ = self.make_ctx()
        tool = ctx.runtime.registry.get("task_create")
        result = tool.call({"goal": "x", "steps": "not a list"})
        self.assertFalse(result.ok)

    def test_task_status_lists(self) -> None:
        ctx, _ = self.make_ctx()
        self.store.create(CHAT, "goal ek", ["a"])
        tool = ctx.runtime.registry.get("task_status")
        result = tool.call({"limit": 3})
        self.assertTrue(result.ok)
        self.assertIn("goal ek", result.content)


class PollAdvancesTasksTest(TaskTestBase):
    def test_poll_run_advances_one_step(self) -> None:
        ctx, provider = self.make_ctx([ModelReply(text="step ka result")])
        self.store.create(CHAT, "lamba kaam", ["pehla", "doosra"])

        class NoUpdates(FakeTelegram):
            def get_updates(self, offset=0, timeout=0):
                return []

        ctx.telegram = NoUpdates()
        with mock.patch.object(job, "build_context", return_value=ctx), \
             mock.patch.object(poll_job, "build_context", return_value=ctx):
            code = poll_job.run(env={"LOG_LEVEL": "CRITICAL"})

        self.assertEqual(code, 0)
        self.assertEqual(self.fake.tables["tasks"][0]["cursor"], 1)
        self.assertIn("step 1/2 done", ctx.telegram.last_text)


if __name__ == "__main__":
    unittest.main()

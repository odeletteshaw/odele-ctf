"""Offline characterization of worker entry points, wire events and ownership."""
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from queue import Queue
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from agent import config, loop, taskbuilder
from agent.loop import SolveResult
from backend.worker_events import WorkerChannel
from backend.worker import worker_main


class WorkerContract(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(taskbuilder, "_RUN_ROOT", self.root))
        self.queue = Queue()
        self.guidance = Queue()

    def run_worker(self, **spec):
        worker_main(dict(category="misc", description="example", **spec), self.queue, self.guidance)
        events = list(self.queue.queue)
        self.assertEqual(events[-1], {"type": "__done__"})
        self.assertEqual(sum(e["type"] == "__done__" for e in events), 1)
        self.assertFalse(list(self.root.iterdir()))
        return events

    def test_public_tuple_and_lifetime(self):
        built = taskbuilder.build_task({"category": "misc", "description": "input"})
        self.assertIsInstance(built, tuple)
        known, tools, system, prompt, close, ctx = built
        self.addCleanup(close)
        self.assertIsNone(known)
        self.assertIsNone(ctx)
        self.assertTrue(tools and system)
        self.assertEqual(prompt, "Challenge description: input")
        self.assertEqual(len(list(self.root.iterdir())), 1)
        close()
        close()
        self.assertFalse(list(self.root.iterdir()))

    def test_guidance_result_and_writeup_order(self):
        self.guidance.put("note")
        def fake(*args, guidance, on_event, **kwargs):
            self.assertEqual(guidance(), "note")
            self.assertIsNone(guidance())
            on_event({"type": "message", "text": "hello"})
            return SolveResult("flag{sample}", "done", 0)
        with patch("backend.worker.solve", side_effect=fake), \
             patch("backend.worker.generate_writeup", return_value="summary") as report:
            events = self.run_worker()
        self.assertEqual([e["type"] for e in events],
                         ["status", "message", "status", "writeup", "__done__"])
        self.assertEqual(events[0]["status"], "running")
        self.assertEqual(events[2]["status"], "solved")
        self.assertEqual(events[3]["text"], "summary")
        self.assertEqual(report.call_args.args[1], [events[1]])

    def test_error_after_allocation(self):
        with patch("backend.worker.solve", side_effect=RuntimeError("offline")):
            events = self.run_worker()
        self.assertEqual(events[:-1], [
            {"type": "status", "status": "running"},
            {"type": "status", "status": "error", "error": "RuntimeError: offline"},
        ])

    def test_early_return_uses_raw_local_events(self):
        def local(spec, *, on_event, **options):
            on_event({"type": "tool_result", "output": "target not found"})
            return SolveResult("test", "", 0)
        with patch("backend.worker.local_runner", return_value=local):
            events = self.run_worker(known_flag="test")
        self.assertEqual([e["type"] for e in events], ["status", "tool_result", "status", "__done__"])
        self.assertEqual(events[2]["status"], "solved")

    def test_console_event_order_and_deduplication(self):
        def fake(*args, on_event, **kwargs):
            for trusted in (False, True, True):
                on_event({"type": "tool_result", "trusted": trusted, "output": "TARGET NOT FOUND"})
            return SolveResult(None, "", 0)
        with patch("backend.worker.solve", side_effect=fake):
            events = self.run_worker()
        self.assertEqual([e["type"] for e in events], [
            "status", "tool_result", "status", "tool_result", "tool_result", "status", "__done__"])
        self.assertEqual(events[2]["error"], "TARGET_NOT_FOUND")
        self.assertEqual(events[-2]["status"], "needs_human")

    def test_task_snapshot_and_late_resources(self):
        spec = {"failed": [{"name": "old"}], "team": [{"items": []}]}
        task = taskbuilder.prepare_platform(spec)
        self.addCleanup(task.close)
        task.platform["failed"][0]["name"] = "new"
        task.spec["team"][0]["items"].append("local")
        self.assertEqual(spec, {"failed": [{"name": "old"}], "team": [{"items": []}]})
        released = []
        task.resources.callback(lambda: released.append(task.workdir.exists()))
        task.close()
        task.close()
        self.assertEqual(released, [True])
        self.assertFalse(task.workdir.exists())

    def test_partial_build_rolls_back(self):
        released = []

        def fail(task):
            task.resources.callback(released.append, 1)
            task.resources.callback(released.append, 2)
            raise ValueError("partial")

        with patch.object(taskbuilder, "workflow_for") as workflow:
            workflow.return_value.build.side_effect = fail
            with self.assertRaisesRegex(ValueError, "partial"):
                taskbuilder.build_task({"category": "misc"})
        self.assertEqual(released, [2, 1])
        self.assertFalse(list(self.root.iterdir()))

    def test_cleanup_failure_precedes_done_and_preserves_status(self):
        def close():
            self.queue.put({"type": "released"})
            raise RuntimeError("close")

        built = taskbuilder.Built(None, [], "", "", close, None)
        with patch.object(taskbuilder, "build_task", return_value=built), \
             patch("backend.worker.solve", return_value=SolveResult(None, "", 0)):
            events = self.run_worker()
        self.assertEqual(events[-3]["status"], "needs_human")
        self.assertEqual(events[-2], {"type": "released"})

    def test_parallel_worker_overrides_and_thread_reuse(self):
        barrier = Barrier(2)
        original = config.current_provider()

        def local(spec, **kwargs):
            spec["args"].append(1)
            barrier.wait(timeout=5)
            read = config.bind_provider(config.current_provider)
            provider = shared.submit(read).result(timeout=5)
            return SolveResult(provider.api_key, "", 0)

        def invoke(key):
            queue = Queue()
            spec = dict(args=[], llm_api_key=key, known_flag=key)
            worker_main(spec, queue, Queue())
            return spec["args"], list(queue.queue)[-2]["status"], config.current_provider()

        with ThreadPoolExecutor(1) as shared, ThreadPoolExecutor(2) as workers, \
             patch("backend.worker.local_runner", return_value=local):
            shared.submit(config.current_provider).result()
            outcomes = list(workers.map(invoke, ["sample-a", "sample-b"]))
            self.assertEqual(shared.submit(config.current_provider).result(), original)
        self.assertEqual(outcomes, [([], "solved", original)] * 2)
        self.assertEqual(config.current_provider(), original)

    def test_nested_overrides_and_exception_restore(self):
        with config.provider_scope("sample-parent") as parent:
            self.assertNotIn("sample-parent", repr(parent))
            with patch.object(config, "DEFAULT_MODEL", "updated"), \
                 patch("backend.worker.local_runner", side_effect=ValueError("stop")):
                events = self.run_worker(llm_api_key="sample-child")
                self.assertEqual(events[0]["status"], "error")
                self.assertIs(config.current_provider(), parent)
                with config.provider_scope(""):
                    self.assertEqual(config.current_provider(), parent)


class ChannelContract(TestCase):
    def test_snapshot_and_terminal_event(self):
        queue = Queue()
        channel = WorkerChannel(queue, Queue())
        event = {"type": "message", "args": {"values": [1]}}
        channel.observe(event)
        event["args"]["values"].append(2)
        delivered = queue.get_nowait()
        self.assertEqual(delivered["args"]["values"], [1])
        delivered["args"].clear()
        self.assertEqual(channel.history[0]["args"], {"values": [1]})
        channel.finish()
        channel.finish()
        channel.put(event)
        channel.observe(event)
        self.assertEqual(list(queue.queue), [{"type": "__done__"}])
        self.assertEqual(len(channel.history), 1)

    def test_decisions_mentions_and_timeout(self):
        queue, approvals = Queue(), Queue()
        channel = WorkerChannel(queue, Queue(), approvals, Queue())
        request = {"node": 7}
        approvals.put(("other", True))
        approvals.put(("7", False))
        approvals.put(("*", True))
        self.assertFalse(channel.approve(request))
        self.assertTrue(channel.approve(request))
        with patch("backend.worker_events.time.monotonic", side_effect=[0, 901]):
            self.assertFalse(channel.approve(request))
        self.assertIn("No reply", channel.ask_user(request))
        self.assertEqual([(e["type"], e["status"]) for e in queue.queue],
                         [("approval", "timeout"), ("mention", "pending"), ("mention", "timeout")])
        self.assertFalse(channel.history)
        detached = WorkerChannel(queue, Queue())
        self.assertTrue(detached.approve(request))
        self.assertIn("No user", detached.ask_user(request))


class ResourceContract(TestCase):
    def test_clients_close_on_return_and_raise(self):
        with config.provider_scope("sample"), patch.object(loop, "OpenAI") as factory:
            client = factory.return_value
            client.chat.completions.create.return_value.choices[0].message.content = "text"
            self.assertEqual(loop.complete("", ""), "text")
            self.assertEqual(loop.generate_writeup("", [], None), "text")
            with patch.object(loop, "run_loop", side_effect=RuntimeError("stop")):
                with self.assertRaisesRegex(RuntimeError, "stop"):
                    loop.solve([], "", "")
            self.assertEqual(client.close.call_count, 3)
            self.assertEqual(factory.call_args.kwargs["api_key"], "sample")

    def test_client_failure_and_close_error_do_not_replace_fallback(self):
        with config.provider_scope("sample"), patch.object(loop, "OpenAI") as factory, \
             patch("builtins.print"):
            client = factory.return_value
            client.chat.completions.create.side_effect = RuntimeError("offline")
            client.close.side_effect = RuntimeError("cleanup")
            self.assertEqual(loop.complete("", ""), "")
            self.assertEqual(loop.generate_writeup("", [], None), "")
            self.assertEqual(client.close.call_count, 2)

    def test_unconfigured_cli_still_skips_client(self):
        with patch.object(config, "API_KEY", None), patch.object(loop, "OpenAI") as factory:
            self.assertEqual(loop.complete("", ""), "")
            self.assertEqual(loop.generate_writeup("", [], None), "")
            with self.assertRaisesRegex(RuntimeError, "No API key"):
                loop.solve([], "", "")
            factory.assert_not_called()

    def test_failed_schema_closes_connection(self):
        from backend import db

        with TemporaryDirectory() as root, patch.object(db.sqlite3, "connect") as connect:
            conn = connect.return_value
            conn.executescript.side_effect = ValueError("schema")
            with self.assertRaisesRegex(ValueError, "schema"):
                db.connect(Path(root) / "temp.db")
            conn.close.assert_called_once_with()

    def test_app_repeated_lifespan_in_isolated_process(self):
        script = """
import asyncio
import threading
from unittest.mock import patch
from backend import app
app._init_console()

async def check():
    for _ in range(2):
        started = threading.Event()
        seen = []
        def step():
            seen.append(threading.current_thread())
            started.set()
        with patch.object(app.controller, "step", step):
            async with app._lifespan(app.app):
                assert await asyncio.to_thread(started.wait, 3)
            assert all(not t.is_alive() for t in seen)
    app.manager.close()
    app.settings.close()

asyncio.run(check())
"""
        with TemporaryDirectory() as root:
            result = subprocess.run(
                [sys.executable, "-W", "error::ResourceWarning", "-c", script],
                env=dict(os.environ, ODELE_DB=str(Path(root) / "temp.db")),
                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("ResourceWarning", result.stderr)

"""Offline lifecycle tests. No binary, external model or platform."""

import unittest
from queue import Queue
from types import SimpleNamespace
from unittest.mock import patch

from agent.categories.pwn import evaluate, local
from agent.local_benchmarks import local_runner
from agent.loop import SolveResult
from backend.worker import worker_main


class LocalProcessTests(unittest.TestCase):
    spec = dict(category="pwn", name="overflow_auth", known_flag="flag{unit-test}",
                team=[{"id": "foreign"}], context="foreign-context")

    def test_boundary(self):
        for attrs in (dict(manual=True), dict(ctf2_token="fake"), dict(known_flag=None),
                      dict(name="real_ret2win"), dict(name="unknown"), dict(urls=["dummy"]),
                      dict(targets=["dummy"]), dict(remote_service="dummy"), dict(attachments=["x"])):
            with self.subTest(attrs=attrs):
                spec = self.spec | attrs
                self.assertIsNone(local_runner(spec))
                with self.assertRaises(ValueError):
                    local.run_spec(spec)
        with self.assertRaises(ValueError):
            local.run_fixture(SimpleNamespace(binary=True), "", "test")

    def test_all_simulated_adapters(self):
        self.assertEqual(set(local.SIMULATED), set(evaluate.CHALLENGES) - {"real_ret2win"})
        with patch.object(local, "solve", return_value=SolveResult(None, "", 0)) as fake:
            for name, module in local.SIMULATED.items():
                with self.subTest(name=name):
                    self.assertIs(local_runner(self.spec | dict(name=name)), local.run_spec)
                    target = evaluate._make(module, self.spec["known_flag"])
                    self.addCleanup(evaluate._cleanup, target)
                    evaluate._solve(target, module.DESCRIPTION)
                    tools, system, user = fake.call_args.args
                    self.assertEqual([t.name for t in tools],
                                     ["send_input", "run_python", "local_process_history"])
                    self.assertIn("Pwn 模拟进程", system)
                    self.assertNotIn("local_http_history", system)
                    self.assertNotIn(self.spec["known_flag"], system + user)
            self.assertEqual(fake.call_count, 8)

    def test_worker_history_and_review(self):
        snapshots = []

        def fake(tools, system, user, on_event, **options):
            self.assertNotIn("foreign-context", user)
            history = tools[-1]
            self.assertFalse(history.flag_source)
            snapshots.append(history.handler({}))
            for output in ("private", "Error: private", "[process crashed] private"):
                on_event(dict(type="tool_result", tool="send_input", output=output))
            self.assertEqual(history.handler({"kind": "error"}), "error=1")
            return SolveResult(self.spec["known_flag"], "", 3)

        with patch.object(local, "solve", fake), patch("sqlite3.connect", side_effect=AssertionError):
            for _ in range(2):
                queue = Queue()
                worker_main(self.spec, queue, Queue())
                events = list(queue.queue)
                self.assertEqual(events[-2]["status"], "solved", events)
                self.assertEqual(events[-1]["type"], "__done__")
                self.assertEqual([e["node"] for e in events if e.get("status") == "start"],
                                 ["pwn-setup", "pwn-local", "pwn-review"])
                review = next(e["text"] for e in events if e["type"] == "message")
                self.assertIn("returned=1, error=1, crashed=1", review)
                self.assertNotIn("private", review)
        self.assertEqual(snapshots, ["returned=0, error=0, crashed=0"] * 2)

    def test_error_stops_before_review(self):
        events = []
        with patch.object(local, "solve", side_effect=RuntimeError("offline")):
            with self.assertRaisesRegex(RuntimeError, "offline"):
                local.run_spec(self.spec, on_event=events.append)
        self.assertEqual((events[-1]["node"], events[-1]["status"]), ("pwn-local", "error"))
        self.assertFalse(any(e.get("node") == "pwn-review" for e in events))

import os
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest.mock import patch

from agent.categories.web import local
from agent.loop import SolveResult
from agent.local_benchmarks import local_runner
from backend.worker import worker_main


class LocalWebTests(unittest.TestCase):
    spec = dict(name="sqli_login", category="web", known_flag="flag{test-only}",
                team=[{"id": "unrelated"}], context="foreign-context")

    def test_routing(self):
        self.assertIs(local_runner(self.spec), local.run_spec)
        for change in (dict(ctf2_token="dummy"), dict(manual=True), dict(name=None),
                       dict(known_flag=None), dict(category="misc")):
            self.assertIsNone(local_runner(self.spec | change))

    def test_worker_isolation(self):
        queue = Queue()
        histories = []

        def fake(tools, system, user, on_event, **options):
            handlers = {t.name: t for t in tools}
            self.assertEqual(set(handlers), {"http_request", "run_python", "local_http_history"})
            self.assertIn("本地 Web 模拟评测", system)
            self.assertNotIn("foreign-context", user)
            self.assertNotIn(self.spec["known_flag"], user + system)
            history = handlers["local_http_history"]
            self.assertFalse(history.flag_source)
            histories.append(history.handler({}))
            on_event(dict(type="tool_result", tool="http_request",
                          output="HTTP 200\nprivate target not found"))
            self.assertEqual(history.handler({"status": "200"}), "200")
            self.assertEqual(history.handler({"status": "404"}), "(empty)")
            return SolveResult(None, "", 1)

        connect = sqlite3.connect

        def fixture_db(path, **kwargs):
            self.assertEqual(path, ":memory:")
            return connect(path, **kwargs)

        with patch.object(local, "solve", fake), patch("sqlite3.connect", side_effect=fixture_db):
            for _ in range(2):
                worker_main(self.spec, queue, Queue())
        events = list(queue.queue)
        self.assertEqual(histories, ["(empty)", "(empty)"], events)
        self.assertEqual([e["status"] for e in events if e["type"] == "status"],
                         ["running", "failed"] * 2)
        self.assertEqual(sum(e["type"] == "__done__" for e in events), 2)
        self.assertNotIn("private", str([e for e in events if e["type"] == "message"]))

    def test_reject_nonlocal_fixture(self):
        with self.assertRaises(ValueError):
            local.prepare("https://example.invalid", None, None)

    def test_entrypoints_in_fresh_interpreter(self):
        # Catch imports even if other tests already loaded the legacy modules.
        script = """
import runpy, sys
from queue import Queue
from unittest.mock import patch
from agent.loop import SolveResult
from backend.worker import worker_main

with patch("agent.categories.web.local.solve", return_value=SolveResult(None, "", 0)) as fake:
    sys.argv = ["evaluate.py", "sqli_login"]
    runpy.run_module("agent.categories.web.evaluate", run_name="__main__")
    fake.assert_called_once()
    cli = fake.call_args
    queue = Queue()
    worker_main(dict(category="web", name="sqli_login", known_flag="test",
                     attachments=["sample.txt"]),
                queue, Queue())
    assert fake.call_count == 2, list(queue.queue)
    assert "sample content" in fake.call_args.args[2]
    assert cli.args[1] == fake.call_args.args[1]
    assert [t.name for t in cli.args[0]] == [t.name for t in fake.call_args.args[0]]
forbidden = {"agent.team", "agent.memory", "agent.skills", "agent.taskbuilder",
             "agent.categories.web.agent", "backend.settings"}
assert not forbidden.intersection(sys.modules), forbidden.intersection(sys.modules)
"""
        root = Path(__file__).resolve().parents[3]
        with TemporaryDirectory() as folder:
            (Path(folder) / "sample.txt").write_text("sample content")
            proc = subprocess.run([sys.executable, "-c", script], cwd=folder,
                                  env={**os.environ, "PYTHONPATH": str(root), "ODELE_EVAL_DIR": ""},
                                  capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

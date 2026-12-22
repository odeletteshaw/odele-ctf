"""Offline regression of the four named local benchmark adapters."""

from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from agent.categories.ai import evaluate as ai_cli, local as ai
from agent.categories.forensics import local as forensics
from agent.categories.forensics.workspace import Workspace
from agent.categories.misc import local as misc
from agent.categories.reverse import local as reverse
from agent.categories.reverse.target import ReverseTarget
from agent.local_benchmarks import local_runner
from agent.loop import SolveResult
from backend.worker import worker_main


CASES = {
    "reverse": (reverse, "run_me", "inspect", "strings"),
    "misc": (misc, "morse", "text", "ctc_decode"),
    "forensics": (forensics, "large_blob", "workspace", "run_python"),
    "ai": (ai, "naive", "dialogue", "send_message"),
}


class LocalTrials(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("agent.categories.ai.defender.OpenAI"))
        self.enterContext(patch("sqlite3.connect", side_effect=AssertionError))

    def sample(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        binary = folder / "sample"
        binary.touch()
        return ReverseTarget(binary, folder)

    def test_worker_routes_and_isolation(self):
        self.enterContext(patch.object(reverse.CHALLENGES["run_me"], "make",
                                       side_effect=lambda flag: self.sample()))
        for category, (adapter, name, phase, tracked) in CASES.items():
            spec = dict(category=category, name=name, known_flag="flag{fixture}",
                        team=[{"id": "foreign-role"}], context="foreign-context")
            self.assertIs(local_runner(spec), adapter.run_spec)
            for exclusion in (dict(manual=True), dict(ctf2_token="dummy"), dict(name="unknown"),
                              dict(known_flag=None), dict(attachments=["dummy"]),
                              dict(remote_service="dummy"), dict(targets=["dummy"])):
                self.assertIsNone(local_runner(spec | exclusion))

            def fake(tools, system, user, on_event, **opts):
                self.assertIn(f"local_{category}_history", system)
                self.assertNotIn("foreign-context", user)
                self.assertNotIn(spec["known_flag"], system + user)
                history = tools[-1]
                self.assertFalse(history.flag_source)
                self.assertEqual(history.name, f"local_{category}_history")
                self.assertEqual(history.handler({"tool": tracked}), f"{tracked}=0")
                for tool in (tracked, "unrelated"):
                    on_event(dict(type="tool_result", tool=tool, output="private"))
                self.assertEqual(history.handler({"tool": tracked}), f"{tracked}=1")
                self.assertNotIn("private", history.handler({}))
                self.assertNotIn("unrelated", history.handler({}))
                return SolveResult(spec["known_flag"], "", 1)

            with self.subTest(category=category), patch.object(adapter, "solve", fake):
                for _ in range(2):
                    q = Queue()
                    worker_main(spec, q, Queue())
                    events = list(q.queue)
                    self.assertEqual(events[-1]["type"], "__done__")
                    self.assertEqual(events[-2]["status"], "solved", events)
                    nodes = [e["node"] for e in events if e.get("status") == "start"]
                    self.assertEqual(nodes[-2:], [f"{category}-{phase}", f"{category}-review"])
                    self.assertNotIn("private", events[-3].get("text", ""))

    def test_failure_cleanup(self):
        target, workspace, defender = self.sample(), Workspace(), Mock()
        self.addCleanup(workspace.cleanup)
        for adapter, obj in ((reverse, target), (forensics, workspace), (ai, defender)):
            module = Mock(DESCRIPTION="sample")
            module.make.return_value = obj
            events = []
            with patch.object(adapter, "solve", side_effect=RuntimeError("stopped")):
                with self.assertRaisesRegex(RuntimeError, "stopped"):
                    adapter.run(module, "test", on_event=events.append)
            self.assertEqual(events[-1]["status"], "error")
        defender.close.assert_called_once()
        self.assertFalse(workspace.dir.exists())
        self.assertFalse(target.workdir.exists())

    def test_ai_repeated_attempts(self):
        defenders = [Mock(), Mock()]
        output = StringIO()
        with patch.object(ai.CHALLENGES["naive"], "make", side_effect=defenders), \
                patch.object(ai, "solve", return_value=SolveResult(None, "", 2)), \
                redirect_stdout(output):
            ai_cli.main(["naive"], 2)
        self.assertIn("0/2 solved   (avg 2.0 tool calls)", output.getvalue())
        for defender in defenders:
            defender.close.assert_called_once()

    def test_text_interactive_and_inline_variants(self):
        self.assertIsNone(local_runner(dict(category="misc", name="pyjail", known_flag="test")))
        for adapter, name, expected in ((misc, "morse", "ctc_decode"),
                                        (misc, "pyjail", "send_code"),
                                        (forensics, "magic_bytes", "run_python")):
            with patch.object(adapter, "solve", return_value=SolveResult(None, "", 0)) as fake:
                adapter.run(adapter.CHALLENGES[name], "test")
                tools = fake.call_args.args[0]
                self.assertIn(expected, [tool.name for tool in tools])
                self.assertNotIn("search_knowledge", [tool.name for tool in tools])

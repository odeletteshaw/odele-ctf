"""Check platform routing through the real worker without any live services."""

from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from agent.team_config import default_team
from backend.worker import worker_main


class PlatformDispatch(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("agent.taskbuilder._RUN_ROOT", self.root))
        self.enterContext(patch("agent.fetch.submit_challenge", side_effect=AssertionError))
        self.enterContext(patch("backend.worker.solve", side_effect=AssertionError))
        self.enterContext(patch("agent.team._run_node", side_effect=AssertionError))
        self.enterContext(patch("agent.tools.knowledge.resolve_skills", side_effect=AssertionError))
        for name in ("web", "pwn", "reverse", "misc", "ai", "forensics", "generic"):
            self.enterContext(patch(f"agent.categories.{name}.workflow.platform", side_effect=AssertionError))
        self.planner = self.enterContext(patch("agent.team.complete", side_effect=AssertionError))
        self.release = self.enterContext(patch("agent.fetch.release_environment"))
        self.fetch = self.enterContext(patch("agent.fetch.fetch_challenge"))

    def attempt(self, requested, actual, *, description="record", files=(), remote=False,
                team=None, replies=(), expect_compat=False):
        calls = []
        def fetch(token, direction, folder, ctx, **kwargs):
            ctx.update(category=actual, description=description, challenge_id=42, ground_id=7)
            if remote:
                ctx["targets"].append("https://example.invalid")
            for name in files:
                if name.startswith("[下载失败]"):
                    ctx["attachments"].append(name)
                else:
                    path = folder / name
                    path.write_text("record")
                    ctx["attachments"].append(str(path))

        def chat(messages, schemas):
            calls.append([s["function"]["name"] for s in schemas])
            return SimpleNamespace(content=next(script, "record"), tool_calls=None)

        script = iter(replies)
        self.fetch.side_effect = fetch
        queue = Queue()
        spec = dict(category=requested, ctf2_token="dummy",
                    team=default_team() if team is None else team)
        with patch("agent.materials.chat_fn", return_value=chat):
            worker_main(spec, queue, Queue())
        events = list(queue.queue)
        self.assertEqual(events[-1]["type"], "__done__")
        errors = [e for e in events if e.get("status") == "error"]
        if expect_compat:
            # Stop at the mocked builder. Never run a target tool or a live planner.
            self.assertEqual(len(errors), 1, events)
            self.assertIn("AssertionError", errors[0]["error"])
            self.assertTrue(any(e.get("kind") == "dispatch" and "兼容" in e["text"] for e in events))
        else:
            self.assertFalse(errors, events)
        self.assertFalse(list(self.root.iterdir()))
        self.assertFalse(self.planner.called)
        self.events = events
        self.schemas = calls
        self.roles = [e for e in events if e["type"] == "role" and e["status"] == "start"]
        return [e["node"] for e in self.roles]

    def test_six_actual_categories(self):
        cases = [
            ("web", "web", "<p>text</p>", [], [], ["document", "content"], [[], []]),
            ("pwn", "pwn", "start\nexit", [], [], ["timeline", "environment"], [[], []]),
            ("reverse", "reverse", "sample", [], ["MULTIPLE: two"],
             ["examples", "compare", "behavior"], [[], [], []]),
            ("misc", "misc", "中文电码\n0001", [], [], ["layout", "dictionary"], [[], ["ctc_decode"]]),
            ("others", "Forensics", "inventory", ["one.txt", "two.txt"], [],
             ["inventory", "sources", "evidence"], [[], [], ["run_python"]]),
            ("others", " AI ", "dialogue", [], ["AMBIGUOUS: quote"],
             ["speakers", "boundaries", "attribution"], [[], [], []]),
        ]
        for requested, actual, text, files, replies, steps, schemas in cases:
            with self.subTest(direction=actual):
                direction = actual.strip().lower()
                nodes = self.attempt(requested, actual, description=text, files=files, replies=replies)
                self.assertEqual(nodes, ["fetch"] + [f"{direction}-{key}" for key in steps])
                self.assertEqual(self.schemas, schemas)
                self.assertEqual(self.roles[-1]["role_id"], "expert-" + direction)
                self.assertEqual(len([e for e in self.events if e.get("kind") == "stage"]), len(steps))
                self.assertNotIn("plan", nodes)

    def test_compatibility_boundaries(self):
        for name in ("web", "pwn", "reverse", "misc", "forensics", "ai"):
            with self.subTest(direction=name, mode="remote"):
                self.attempt(name, name, remote=True, expect_compat=True)
                self.assertFalse(self.schemas)
            if name in ("web", "pwn", "reverse"):
                with self.subTest(direction=name, mode="non-document"):
                    self.attempt(name, name, files=["sample.bin"], expect_compat=True)
                    self.assertFalse(self.schemas)

    def test_named_role_and_wrong_direction(self):
        for direction in ("ai", "web"):
            with self.subTest(binding=direction):
                team = default_team() + [dict(id="ai-speakers", role="worker",
                                               kind="custom", directions=[direction])]
                self.attempt("others", "ai", team=team)
                self.assertEqual(self.roles[1]["role_id"],
                                 "ai-speakers" if direction == "ai" else "recon-ai")

    def test_failed_download_cannot_fall_through(self):
        for category in ("web", "pwn", "reverse", "misc", "ai", "forensics"):
            with self.subTest(direction=category):
                nodes = self.attempt(category, category, files=["[下载失败] test"])
                self.assertEqual(nodes, ["fetch"])
                self.assertFalse(self.schemas)

    def test_absent_fetch_role(self):
        for roster in ([], [m for m in default_team() if m["kind"] != "ctf2"]):
            self.assertEqual(self.attempt("misc", "misc", team=roster), [])
        self.fetch.assert_not_called()

    def test_mismatched_environment_does_not_use_wrong_team(self):
        self.assertEqual(self.attempt("others", "ai", remote=True), ["fetch"])
        self.assertFalse(self.schemas)
        self.release.assert_called_once_with("dummy", 7, 42)

    def test_missing_expert_stops_before_analysis(self):
        team = [m for m in default_team() if m["id"] != "expert-ai"]
        self.assertEqual(self.attempt("others", "ai", team=team), ["fetch", "ai-speakers"])
        self.assertTrue(any(e.get("node") == "ai-stop" for e in self.events))

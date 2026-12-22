"""Integration tests from worker submission through category-owned material phases."""
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from agent.team_config import default_team
from backend.worker import worker_main


class MaterialTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch("agent.taskbuilder._RUN_ROOT", self.root / "runs"))
        self.planner = self.enterContext(patch("agent.team.complete", side_effect=AssertionError))
        self.catalog = self.enterContext(patch("agent.team.resolve", side_effect=AssertionError))
        self.files = []
        for name in ("one", "two"):
            path = self.root / name
            path.write_text("data")
            self.files.append(str(path))

    def attempt(self, category, replies, **kwargs):
        self.calls = []
        answers = iter(replies)
        def chat(messages, schemas):
            self.calls.append((messages[0]["content"], messages[1]["content"],
                               [t["function"]["name"] for t in schemas]))
            return SimpleNamespace(content=next(answers), tool_calls=None)
        q = Queue()
        spec = dict(category=category, description="test", team=default_team(), manual=True)
        with patch("agent.materials.chat_fn", return_value=chat):
            worker_main(spec | kwargs, q, Queue())
        events = list(q.queue)
        self.assertFalse([e for e in events if e.get("status") == "error"], events)
        self.planner.assert_not_called()
        self.catalog.assert_not_called()
        self.assertEqual(events[-1]["type"], "__done__")
        self.assertFalse(list((self.root / "runs").iterdir()))
        self.report = next(e["text"] for e in events if e["type"] == "writeup")
        return [e["node"] for e in events if e["type"] == "role" and e["status"] == "start"]

    def test_forensics_material_count_and_tool_gates(self):
        self.assertEqual(self.attempt("forensics", ["inline"]), ["forensics-inline"])
        self.assertEqual(self.calls[0][2], ["run_python"])
        nodes = self.attempt("forensics", ["listing", "sources", "answer"], attachments=self.files)
        self.assertEqual(nodes, ["forensics-inventory", "forensics-sources", "forensics-evidence"])
        self.assertEqual([c[2] for c in self.calls], [[], [], ["run_python"]])
        self.assertIn("listing", self.calls[-1][1])
        self.assertIn("sources", self.calls[-1][1])
        self.assertNotIn("来源整理员", self.calls[-1][0])

    def test_missing_skips_downstream(self):
        self.assertEqual(self.attempt("misc", ["MISSING: file"], attachments=self.files),
                         ["misc-format"])
        self.assertIn("MISSING", self.report)
        self.assertEqual(self.attempt("forensics", [], description=""), [])
        self.assertIn("未收到", self.report)

    def test_misc_uses_only_required_skills(self):
        self.assertEqual(self.attempt("misc", ["text"]), ["misc-text"])
        self.assertFalse(self.calls[0][2])
        nodes = self.attempt("misc", ["layout", "answer"], description="中文电码\n0001")
        self.assertEqual(nodes, ["misc-layout", "misc-dictionary"])
        self.assertEqual([c[2] for c in self.calls], [[], ["ctc_decode"]])
        self.assertEqual(self.attempt("misc", ["format", "table"], attachments=self.files),
                         ["misc-format", "misc-table"])

    def test_ai_ambiguity_controls_handoff(self):
        self.assertEqual(self.attempt("ai", ["record", "quote"]), ["ai-speakers", "ai-attribution"])
        self.assertEqual(self.attempt("ai", ["AMBIGUOUS: line 1", "line 1 is A", "quote"]),
                         ["ai-speakers", "ai-boundaries", "ai-attribution"])
        self.assertIn("line 1 is A", self.calls[-1][1])
        self.assertFalse(any(c[2] for c in self.calls))

    def test_documents_do_not_construct_target_tools(self):
        with patch("agent.categories.web.agent.new_http_client", side_effect=AssertionError):
            self.assertEqual(self.attempt("web", ["heading", "body"], description="<h1>heading</h1>"),
                             ["web-document", "web-content"])
        self.assertEqual(self.attempt("pwn", ["events", "status"], description="start\nexit 0"),
                         ["pwn-timeline", "pwn-environment"])
        self.assertEqual(self.attempt("reverse", ["MULTIPLE: 1,2", "compare", "out"]),
                         ["reverse-examples", "reverse-compare", "reverse-behavior"])
        self.assertFalse(any(c[2] for c in self.calls))

    def test_failed_download_stops_before_model(self):
        def fetch(_token, _category, _workdir, ctx, **kwargs):
            ctx.update(challenge_id=10, ground_id=20, attachments=["[下载失败] example"])
        with patch("agent.fetch.fetch_challenge", side_effect=fetch), \
             patch("agent.fetch.release_environment") as close:
            self.assertEqual(self.attempt("forensics", [], ctf2_token="dummy", manual=False), ["fetch"])
        self.assertIn("下载不完整", self.report)
        self.assertFalse(self.calls)
        close.assert_called_once()

    def test_platform_documents_are_workspace_scoped(self):
        from agent.materials import document_preview
        folder = self.root / "job"
        folder.mkdir()
        inside = folder / "notes.txt"
        inside.write_text("inside")
        outside = self.root / "private.txt"
        outside.write_text("outside")
        link = folder / "link.txt"
        link.symlink_to(outside)
        preview = document_preview(dict(workdir=folder, attachments=[inside, outside, link]))
        self.assertIn("inside", preview)
        self.assertNotIn("outside", preview)

    def test_missing_role_does_not_borrow_another_category(self):
        roster = [m for m in default_team() if m["id"] != "expert-misc"]
        self.assertEqual(self.attempt("misc", [], team=roster), [])
        self.assertIn("expert", self.report)

    def test_platform_routes_after_fetch(self):
        def fetch(_token, _category, _workdir, ctx, **kwargs):
            ctx.update(challenge_id=10, ground_id=20, description="one\ntwo")
        with patch("agent.fetch.fetch_challenge", side_effect=fetch), \
             patch("agent.fetch.release_environment") as close, \
             patch("agent.fetch.submit_challenge") as submit:
            nodes = self.attempt("misc", ["layout", "answer"], ctf2_token="dummy", manual=False)
        self.assertEqual(nodes, ["fetch", "misc-layout", "misc-text"])
        self.assertIn("one\ntwo", self.calls[0][1])
        close.assert_called_once()
        submit.assert_not_called()

    def test_unsupported_empty_inputs_do_not_reach_planner(self):
        for category in ("web", "pwn", "reverse", "crypto"):
            with self.subTest(category=category):
                expected = ["crypto-input"] if category == "crypto" else []
                self.assertEqual(self.attempt(category, [], description=""), expected)
                self.assertTrue(self.report)

"""Offline tests of the worker's category boundaries, with no model or platform calls."""

import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from agent import memory, skills, taskbuilder, team
from agent.knowledge import search_memories
from agent.local_benchmarks import local_runner
from agent.loop import SolveResult, _openai_chat_fn
from agent.team_config import default_team, team_for_category


class TaskIsolation(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(taskbuilder, "_RUN_ROOT", self.root))

    def test_imports_are_lazy(self):
        script = """
import sys
from agent.taskbuilder import build_task
assert not any(m.startswith("agent.categories.") for m in sys.modules)
_, _, _, _, cleanup, _ = build_task({"category": "misc", "manual": True})
cleanup()
assert {m.split(".")[2] for m in sys.modules if m.startswith("agent.categories.")} == {"misc"}
"""
        subprocess.run([sys.executable, "-c", script], check=True,
                       cwd=Path(__file__).resolve().parents[1], timeout=20)

    def test_lifetime_and_platform_inputs(self):
        for category in ("web", "ai", "misc", "pwn", "reverse", "forensics", "cloud"):
            for platform in (False, True):
                with self.subTest(category=category, platform=platform):
                    spec = dict(category=category, description="example", manual=not platform)
                    if platform:
                        spec["ctf2_token"] = "dummy"
                    _, tools, _, user, cleanup, ctx = taskbuilder.build_task(spec)
                    self.addCleanup(cleanup)
                    self.assertIn("example", user)
                    self.assertEqual(len(list(self.root.iterdir())), 1)
                    if platform:
                        self.assertEqual(ctx["category"], category)
                        self.assertTrue(Path(ctx["workdir"]).is_dir())
                    else:
                        self.assertIsNone(ctx)
                        if category == "ai":
                            self.assertEqual(tools, [])
                    cleanup()
                    cleanup()
                    self.assertFalse(list(self.root.iterdir()))

    def test_platform_targets_not_shared(self):
        web = taskbuilder.workflow_for("web").web
        with patch.object(web, "new_http_client"), patch.object(web, "web_tools_multi") as build:
            contexts = []
            for _ in range(2):
                *_, cleanup, ctx = taskbuilder.build_task(dict(category="web", ctf2_token="dummy"))
                self.addCleanup(cleanup)
                self.assertIs(build.call_args.args[0], ctx["targets"])
                contexts.append(ctx)
            contexts[0]["targets"].append("example.invalid")
            self.assertEqual(contexts[1]["targets"], [])

    def test_text_only_request(self):
        client = Mock()
        create = client.chat.completions.create
        create.return_value.choices = [Mock()]
        _openai_chat_fn(client, "dummy")([], [])
        self.assertNotIn("tools", create.call_args.kwargs)
        self.assertNotIn("tool_choice", create.call_args.kwargs)

    def test_generic_knowledge_uses_requested_category(self):
        with patch("agent.tools.knowledge.resolve_skills", return_value=[]), \
             patch("agent.tools.knowledge.search_techniques", return_value=[]), \
             patch("agent.tools.knowledge.search_memories", return_value=[]) as history:
            _, tools, _, _, cleanup, _ = taskbuilder.build_task({"category": "cloud"})
            self.addCleanup(cleanup)
            next(t for t in tools if t.name == "search_knowledge").handler({"query": "example"})
            history.assert_called_once_with("example", limit=3, category="cloud")

    def test_failure_closes_owned_resources(self):
        fixture = Mock(DESCRIPTION="sample")
        with patch.object(taskbuilder.Task, "fixture", return_value=fixture), \
             patch("agent.categories.ai.agent.redteam_tools", side_effect=RuntimeError("setup")):
            with self.assertRaisesRegex(RuntimeError, "setup"):
                taskbuilder.build_task(dict(category="ai", name="sample"))
        fixture.make.return_value.close.assert_called_once()
        with self.assertRaises(FileNotFoundError):
            taskbuilder.build_task(dict(category="misc", attachments=[str(self.root / "missing")]))
        self.assertFalse(list(self.root.iterdir()))

    def test_web_local_requires_registered_fixture(self):
        spec = dict(category="web", name="sqli_login", known_flag="test")
        for extra in (dict(name="unknown"), dict(targets=["external"]), dict(urls=["other"]),
                      dict(remote_service="other")):
            self.assertIsNone(local_runner(spec | extra))

    def test_roster_and_replanning(self):
        roster = default_team()
        allowed = team_for_category(roster, "misc")
        self.assertIn("expert-misc", {m["id"] for m in allowed})
        self.assertNotIn("expert-web", {m["id"] for m in allowed})
        allowed[0]["skills"].clear()
        self.assertEqual(roster, default_team())
        # Even an explicit planner attempt to reach a foreign role must be dropped.
        plans = ['{"nodes":[{"id":"r","role":"recon-misc"}]}',
                 '{"nodes":[{"id":"x","role":"expert-web"},{"id":"m","role":"expert-misc"}]}']
        with patch.object(team, "complete", side_effect=plans) as lead, \
             patch.object(team, "_run_node", return_value=SolveResult(None, "", 0)) as run, \
             patch.object(team, "_finalize_writeup", return_value="report"):
            team.run_team([], "system", "example", team=roster, category="misc")
        self.assertEqual(lead.call_count, 2)
        self.assertNotIn("expert-web", lead.call_args.args[1])
        members = [call.kwargs["member"]["id"] for call in run.call_args_list]
        self.assertIn("expert-misc", members)
        self.assertNotIn("expert-web", members)
        self.assertNotIn("explorer", members)

    def test_skill_selectors_respect_domain(self):
        cards = [dict(id="shared", tags=["sample"], domain=[]),
                 dict(id="here", tags=["sample"], domain=["misc", "ai"]),
                 dict(id="foreign", tags=["sample"], domain=["web"])]
        with patch.object(skills, "entries", return_value=cards):
            for selector in (["*"], ["tag:sample"], ["here", "foreign", "shared"]):
                self.assertEqual(skills.resolve(selector, category="misc"), cards[:2])

    def test_scoped_lessons(self):
        with patch.object(memory, "legacy_enabled", return_value=True), \
             patch.object(memory, "search_lessons", return_value=[]) as search, \
             patch.object(memory, "add_lesson") as write:
            read = memory.recall_tool(scope="misc")
            read.handler({"query": "example"})
            read.handler({"query": "example", "category": "web"})
            search.assert_called_once_with("example", category="misc", limit=3)
            memory.harvest_lesson_tool(scope="misc").handler(
                {"category": "web", "signal": "example", "action": "test"})
            write.assert_not_called()

    def test_history_filters_before_limit(self):
        path = self.root / "history.db"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE memories(id INTEGER PRIMARY KEY, category, title, content, source, created_at)")
            db.executemany("INSERT INTO memories(category,title,content) VALUES (?, 'same', 'test')",
                           [("misc",), ("web",)])
            db.commit()
        with patch("backend.db.DEFAULT_PATH", path), patch("backend.memory.switch.legacy_enabled", return_value=True):
            hits = search_memories("same", limit=1, category="misc")
            self.assertEqual([r["category"] for r in hits], ["misc"])

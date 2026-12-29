"""Run the real team graph against synthetic plans, tools and transcripts."""
import json
import unittest
from unittest.mock import Mock, patch

from agent import team
from agent.loop import SolveResult, Tool
from agent.team_config import default_team


class CategoryStages(unittest.TestCase):
    def run_graph(self, category, results=(), *, available=(), attachments=0,
                  direct=False, status="", duplicate=False, text="record"):
        events, calls, plans, reviews = [], [], [], []
        r, e = f"recon-{category}", f"expert-{category}"
        roster = [m for m in default_team() if m["id"] in ("lead", r, e, "explorer")]
        tools = [Tool(name, "", {}, Mock(side_effect=AssertionError))
                 for name in set(available) | set(results)]

        def complete(system, user, model=None):
            if system != team.LEAD_SYSTEM:
                reviews.append((system, user))
                return "review"
            plans.append(user)
            first = len(plans) == 1
            nodes = [dict(id=f"n{len(plans)}", role=r if first and not direct else e,
                          needs_approval=status == "denied")]
            if duplicate and first:
                nodes.append(dict(id="old", role=e, depends_on=["n1"]))
            payload = {"nodes": nodes}
            if duplicate and first:
                # 单一主责：两个 expert 节点的计划必须显式声明协作模式（parallel）。
                payload["mode"] = "parallel"
            return json.dumps(payload)

        def node(*args, **kwargs):
            calls.append(kwargs["node"]["id"])
            if status == "exception":
                raise RuntimeError("test")
            if len(calls) == 1:
                for name in results:
                    kwargs["on_event"](dict(type="tool_result", tool=name, trusted=True, output="ok"))
            return SolveResult("flag{sample}" if status == "solved" else None, text,
                               len(results), timed_out=status == "timeout")

        with patch.object(team, "complete", side_effect=complete), \
             patch.object(team, "briefing", return_value=""), \
             patch.object(team, "_run_node", side_effect=node), \
             patch.object(team, "_finalize_writeup", return_value="report"):
            team.run_team(tools, "sys", "example", category=category, team=roster,
                          on_event=events.append, approve=lambda req: False,
                          attachment_count=attachments)
        for tool in tools:
            tool.handler.assert_not_called()
        self.calls, self.plans, self.reviews = calls, plans, reviews
        return [event["node"] for event in events if event.get("kind") == "stage"]

    def test_web_records_and_parallel_role(self):
        stages = self.run_graph("web", ["http_batch", "download_file"])
        self.assertEqual(stages, ["web-handoff", "web-responses", "web-downloads"])
        self.assertIn("explore", self.calls)
        self.assertEqual(self.run_graph("web", direct=True), ["web-no-response"])
        self.assertEqual(len(self.plans), 1)

    def test_session_is_not_replayed(self):
        for category, tool, phase in (("pwn", "send_input", "pwn-session"),
                                      ("ai", "send_message", "ai-transcript"),
                                      ("misc", "send_code", "misc-interactive")):
            with self.subTest(category=category):
                self.assertEqual(self.run_graph(category, [tool], duplicate=True), [phase])
                self.assertEqual(self.calls, ["n1"])
                self.assertEqual(len(self.plans), 1)
                self.run_graph(category, [tool], direct=True, duplicate=True)
                self.assertEqual(self.calls, ["n1"])

    def test_ai_text_only(self):
        self.assertEqual(self.run_graph("ai"), ["ai-documents", "ai-attribution"])
        self.assertEqual(self.calls, ["n1"])
        self.assertEqual(len(self.reviews), 1)

    def test_reverse_needs_both_sources_for_review(self):
        self.assertEqual(self.run_graph("reverse", ["disassemble"], direct=True), ["reverse-static"])
        self.assertFalse(self.reviews)
        stages = self.run_graph("reverse", ["disassemble", "run_binary"], direct=True)
        self.assertEqual(stages, ["reverse-static", "reverse-runtime", "reverse-compare"])
        self.assertEqual(len(self.reviews), 1)
        self.assertEqual(len(self.plans), 1)

    def test_forensics_multi_source(self):
        stages = self.run_graph("forensics", ["run_python"], attachments=2)
        self.assertEqual(stages, ["forensics-files", "forensics-handoff", "forensics-sources"])
        self.assertEqual(len(self.reviews), 1)
        self.assertEqual(self.run_graph("forensics", direct=True), ["forensics-inline"])
        self.assertFalse(self.reviews)
        self.assertIn("forensics-unread", self.run_graph("forensics", attachments=1))

    def test_misc_conflict_does_not_replan(self):
        self.assertEqual(self.run_graph("misc", direct=True, text="flag{one} flag{two}"),
                         ["misc-text", "misc-conflict"])
        self.assertNotIn("flag{one}", self.reviews[0][1])
        self.assertEqual(len(self.plans), 1)
        self.assertEqual(self.run_graph("misc", attachments=1, direct=True), ["misc-files"])

    def test_crypto_never_uses_common_planner(self):
        self.assertEqual(self.run_graph("crypto", direct=True, text="flag{unverified}"),
                         ["crypto-input", "crypto-format"])
        self.assertFalse(self.plans)
        self.assertFalse(self.calls)
        self.assertFalse(self.reviews)

    def test_stops_skip_old_plan_and_handoff(self):
        for status in ("solved", "timeout", "exception", "denied"):
            with self.subTest(status=status):
                self.assertEqual(self.run_graph("misc", status=status, duplicate=True), ["misc-text"])
                self.assertEqual(self.calls, [] if status == "denied" else ["n1"])
                self.assertEqual(len(self.plans), 1)

"""Offline contract tests for the typed Handoff note."""
import unittest

from agent.handoff import Handoff, handoff_for

FIELDS = (
    "challenge", "status", "sender", "receiver", "question", "materials",
    "confirmed", "assumptions", "done", "acceptance", "deadline", "next_check",
)


class HandoffTest(unittest.TestCase):
    def test_twelve_fields_default_empty(self):
        handoff = Handoff()
        self.assertEqual(len(FIELDS), 12)
        for name in FIELDS:
            self.assertEqual(getattr(handoff, name), "")

    def test_to_context_skips_empty(self):
        text = Handoff(done="x").to_context()
        self.assertIn("### done\nx", text)
        for name in FIELDS:
            if name != "done":
                self.assertNotIn(f"### {name}", text)

    def test_roundtrip(self):
        handoff = Handoff(
            challenge="web/sqli_login", status="in_progress", sender="expert-web",
            receiver="reviewer", question="flag 是否可复现", materials="outputs/web1",
            confirmed="evidence", assumptions="sql injection", done="summary",
            acceptance="flag reproduces", deadline="10m", next_check="now",
        )
        text = handoff.to_context()
        self.assertIsInstance(text, str)
        for name in FIELDS:
            self.assertIn(f"### {name}", text)
        self.assertIn("flag 是否可复现", text)
        self.assertIn("evidence", text)

    def test_empty_handoff_renders_empty(self):
        self.assertEqual(Handoff().to_context(), "")

    def test_handoff_for_expert(self):
        handoff = handoff_for("expert", {"summary": "s", "flag": "f", "evidence": "e"})
        self.assertIn("s", handoff.done)
        self.assertIn("e", handoff.confirmed)
        self.assertEqual(handoff.sender, "")
        self.assertEqual(handoff.receiver, "")

    def test_handoff_for_recon(self):
        handoff = handoff_for("recon", {
            "summary": "端口 22 开放",
            "findings": ["port 22 open"],
            "exclusions": ["no sqli"],
        })
        self.assertIn("port 22 open", handoff.confirmed)
        self.assertIn("no sqli", handoff.assumptions)

    def test_handoff_for_triager(self):
        handoff = handoff_for("triager", {
            "primary": "web",
            "candidates": ["web", "misc"],
            "missing": "源码",
        })
        self.assertIn("web", handoff.challenge)
        self.assertIn("源码", handoff.question)
        self.assertIn("web", handoff.assumptions)
        self.assertIn("misc", handoff.assumptions)

    def test_handoff_for_reviewer(self):
        handoff = handoff_for("reviewer", {
            "verdict": "pass",
            "reasons": ["证据充分", "flag 可复现"],
            "needs": "",
        })
        self.assertIn("证据充分", handoff.acceptance)
        self.assertIn("flag 可复现", handoff.acceptance)
        self.assertIn("pass", handoff.done)

    def test_handoff_for_missing_fields_and_unknown_kind(self):
        self.assertEqual(handoff_for("expert", {}), Handoff())
        self.assertEqual(handoff_for("expert", None), Handoff())
        self.assertEqual(handoff_for("unknown", {"summary": "s"}), Handoff())
        partial = handoff_for("expert", {"summary": "s"})
        self.assertIn("s", partial.done)
        self.assertEqual(partial.confirmed, "")
        self.assertEqual(partial.question, "")

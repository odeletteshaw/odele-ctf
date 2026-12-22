"""Isolated known-answer and dispatch tests. No credentials, model or network."""
import json
import unittest
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from agent.categories.crypto.workflow import verify_session
from backend.worker import worker_main


ABC = {"algorithm": "SHA-256", "message": "abc",
       "expected_hex": "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"}
EMPTY = {"algorithm": "SHA3-256", "message": "",
         "expected_hex": "a7ffc6f8bf1ed76651c14756a061d662f580ff4de43b49fa82d80a4b80f8434a"}


class VerificationTests(unittest.TestCase):
    def check(self, doc):
        events = []
        text = doc if isinstance(doc, str) else json.dumps(doc)
        result = verify_session({"description": text}, events.append)
        self.nodes = [e["node"] for e in events if e.get("status") == "start"]
        return result.verdict

    def test_known_answers_and_encodings(self):
        for vector in [ABC, EMPTY, ABC | {"message": "616263", "encoding": "hex"},
                       ABC | {"message": "YWJj", "encoding": "base64"}]:
            self.assertEqual(self.check(vector), "match")
            self.assertEqual(self.nodes, ["crypto-input", "crypto-format", "crypto-parameters",
                                          "crypto-decode", "crypto-verify"])
        self.assertEqual(self.check(ABC | {"message": "abc "}), "mismatch")

    def test_rejections_stop_before_comparison(self):
        for doc in ["", "not JSON", '{"message":"a","message":"b"}', [], {},
                    ABC | {"algorithm": "other"}, ABC | {"message": 7},
                    ABC | {"expected_hex": "00"}, ABC | {"extra": "value"},
                    ABC | {"message": "0", "encoding": "hex"},
                    ABC | {"message": "!!!!", "encoding": "base64"}]:
            self.assertEqual(self.check(doc), "invalid")
            self.assertNotIn("crypto-verify", self.nodes)

    def worker(self, **spec):
        queue = Queue()
        with patch("agent.team.run_team", side_effect=AssertionError), \
             patch("backend.worker.solve", side_effect=AssertionError), \
             patch("agent.taskbuilder.build_task", side_effect=AssertionError), \
             patch("agent.fetch.submit_challenge", side_effect=AssertionError):
            worker_main(dict(category="crypto", **spec), queue, Queue())
        events = list(queue.queue)
        self.assertEqual(events[-1]["type"], "__done__")
        status = [e for e in events if e["type"] == "status"][-1]
        self.assertEqual(status["status"], "needs_human", events)
        self.assertIsNone(status["flag"])
        self.assertEqual(status["flags"], [])
        self.assertNotIn(ABC["expected_hex"], str(events))
        return status

    def test_manual_and_teamless(self):
        for team in ([], [{"id": "lead", "role": "lead"}]):
            status = self.worker(description=json.dumps(ABC), team=team, prior_attempts="old",
                                 context="unrelated", urls=["https://example.invalid"])
            self.assertEqual(status["verification"], "match")
        self.assertEqual(self.worker(name="unknown", known_flag="test")["verification"], "invalid")

    def test_manual_files(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "vector.json"
            path.write_text(json.dumps(ABC))
            self.assertEqual(self.worker(attachments=[str(path)])["verification"], "match")
            path.write_text("x" * (256 * 1024 + 1))
            self.assertEqual(self.worker(attachments=[str(path)])["verification"], "invalid")

    def test_platform_fetch_only(self):
        client = Mock()
        def call(name, args):
            return {"ctf2_agent_whoami": {},
                    "ctf2_agent_next_challenges": {"items": [{"id": 2, "practice_ground_id": 1}]},
                    "ctf2_get_practice_challenge": {"has_container": True,
                                                     "description": json.dumps(ABC)}}[name]
        client.call.side_effect = call
        with patch("agent.fetch.get_client", return_value=client):
            status = self.worker(ctf2_token="dummy")
        self.assertEqual(status["verification"], "match")
        self.assertEqual(status["challenge_id"], 2)
        self.assertEqual(client.call.call_count, 3)

    def test_platform_attachment_and_cleanup(self):
        locations = []
        def fetch(token, category, root, ctx, **kwargs):
            locations.append(root)
            path = root / "vector.json"
            path.write_text(json.dumps(EMPTY))
            ctx.update(challenge_id=4, ground_id=3, attachments=[str(path)])
        with patch("agent.fetch.fetch_challenge", side_effect=fetch):
            self.assertEqual(self.worker(ctf2_token="dummy")["verification"], "match")
        self.assertFalse(locations[0].exists())

    def test_platform_cannot_read_outside_download_root(self):
        with TemporaryDirectory() as folder:
            other = Path(folder) / "other.json"
            other.write_text(json.dumps(ABC))
            def fetch(token, category, root, ctx, **kwargs):
                ctx.update(challenge_id=4, ground_id=3, attachments=[str(other)])
            with patch("agent.fetch.fetch_challenge", side_effect=fetch):
                self.assertEqual(self.worker(ctf2_token="dummy")["verification"], "invalid")

    def test_fresh_worker_avoids_all_solve_imports(self):
        import subprocess
        import sys
        program = """
import sys
from queue import Queue
from backend.worker import worker_main
q = Queue()
worker_main({"category":"crypto", "description":"{}", "team":[{"id":"lead"}]}, q, Queue())
assert list(q.queue)[-2]["verification"] == "invalid"
assert not {"agent.team", "agent.skills", "agent.memory", "agent.categories.crypto.agent",
            "agent.tools.sandbox", "agent.materials"}.intersection(sys.modules)
"""
        subprocess.run([sys.executable, "-c", program], check=True,
                       cwd=Path(__file__).resolve().parents[3], timeout=15)

    def test_both_team_apis_bypass_planner(self):
        from agent import team
        with patch.object(team, "complete", side_effect=AssertionError):
            for entry in (team.run_team, team.run_team_legacy):
                result = entry([], "", json.dumps(ABC), category="crypto", team=[])
                self.assertIsNone(result.result.flag)
                self.assertIn("摘要一致", result.report)
                self.assertEqual(result.flags, [])

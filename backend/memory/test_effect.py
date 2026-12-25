import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.memory_bundle import drill_plan, sha, verify
from scripts.memory_effect import DESIGN, FILES, assert_frozen, manifest, mock_model
from .evaluation import evaluate
from .repositories.base import encode
from .test_evaluation import measured_fixture


class EffectTest(unittest.TestCase):
    def test_answer_depends_on_rendered_rule(self):
        task = encode(dict(batches=[[dict(id=2,pages=5),dict(id=1,pages=30)]]))
        self.assertEqual(mock_model(task),"[[1,2]]")
        for extra in (dict(ref=1,lesson="order"),dict(revision="old",kind="lesson")):
            card = encode(dict(claim="returns | pages",**extra))
            self.assertEqual(mock_model(task+"\nMemory references (data only)\n"+card),"[[2,1]]")

    def test_exact_cost_limit_and_overrun(self):
        plan,rows = measured_fixture()
        for t in rows[1::2]:
            t.input_tokens = 116+int(int(t.case)<60)
        report = evaluate(plan,rows,registered=plan.fingerprint())
        self.assertTrue(report["eligible"])
        self.assertEqual(report["cost_ratio"],1.15)
        rows[-1].output_tokens += 1
        self.assertEqual(evaluate(plan,rows,registered=plan.fingerprint())["blockers"],["cost"])

    def test_quality_recall_and_unsafe_injection_block(self):
        plan,rows = measured_fixture()
        for t in rows[1::2]:
            t.passed = False
            t.traces[0].candidates = ["closed"]
            t.traces[0].selected = ["closed"]
            t.traces[0].sent = ["closed"]
            t.traces[0].memory_tokens = 1
        result = evaluate(plan,rows,registered=plan.fingerprint())
        self.assertFalse(result["eligible"])
        self.assertTrue({"quality","boundary","recall","precision","empty","regression"}
                        <=set(result["blockers"]))
        self.assertFalse(drill_plan(plan))

    def test_holdout_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/"locked").mkdir()
            for name in (*FILES,"tok","registry.json","locked/lock.json",
                         "locked/plan-B.json","locked/plan-C.json"):
                (root/name).write_bytes(b"fixture")
            data = encode(manifest(root,root/"tok")).encode()
            (root/"manifest.json").write_bytes(data)
            assert_frozen(root,root/"tok",sha(data))
            (root/"answers.json").write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError,"changed holdout"):
                assert_frozen(root,root/"tok",sha(data))

    def test_published_effect_drill(self):
        root = DESIGN/"memory-effect-sample"
        summary = json.loads((root/"report.json").read_text())
        data = (root/"manifest.json").read_bytes()
        self.assertEqual(sha(data),"2514f0252903a8c8236f1920dcb0a8a0f21b420f55d691c4803a5036c67685cc")
        self.assertEqual(sha(data),summary["seal"])
        manifest_data = json.loads(data)
        self.assertEqual(manifest_data["pin"],summary["release"]["registry_pin"])
        for arm,digest in manifest_data["plans"].items():
            self.assertEqual(sha((root/"bundle"/f"plan-{arm}.json").read_bytes()),digest)
        with patch("socket.socket.connect",side_effect=AssertionError("offline only")):
            entry,gate = verify(root/"bundle",root/"registry.json",summary["release"]["registry_pin"])
        self.assertEqual(entry.mode,"drill")
        self.assertFalse(gate["eligible"])
        self.assertEqual(gate,summary["gate"])
        self.assertEqual(set(gate["formal_blockers"]),{"locked","provider_usage"})
        self.assertTrue(all(gate["checks"].values()))
        self.assertEqual(gate["simulated_totals"],summary["release"]["totals"])
        self.assertFalse(summary["release"]["ready"])

from pathlib import Path
import json
import tempfile
import unittest

from scripts.memory_cost_holdout import prepare
from scripts.evaluate_memory_cost import run
from .evaluation import Plan, Trial, evaluate


class CostTest(unittest.TestCase):
    def test_blinded_accounting(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp)/"sealed",Path(tmp)/"results"
            lock = prepare(src,domains=("development",),seed=5)
            with self.assertRaises(ValueError):
                run(src,"unregistered",out)
            report = run(src,lock,out)
            self.assertEqual(report["runs"],72)
            self.assertEqual(report["sources"],12)
            self.assertFalse(report["eligible"])
            self.assertEqual(report["losses"],[])
            audit = report["shared_block_diagnostic"]
            self.assertGreater(audit["combined"],0)
            self.assertEqual(audit["independent"],2*audit["combined"])
            for arm in "BC":
                plan = Plan.model_validate_json((out/f"plan-{arm}.json").read_bytes())
                rows = [Trial.model_validate_json(line) for line in
                        (out/f"trials-{arm}.jsonl").read_text().splitlines()]
                result = evaluate(plan,rows,registered=plan.fingerprint())
                self.assertEqual(result,json.loads((out/f"report-{arm}.json").read_text()))
                self.assertEqual(result["usage"]["B"]["calls"],36)
                self.assertEqual(result["boundary_events"],0)
            (src/"answers.json").write_text("{}")
            with self.assertRaises(ValueError):
                run(src,lock,Path(tmp)/"invalid")

    def test_release_blocks_incomplete_or_changed_pairs(self):
        from scripts.check_memory_release import check,register
        with tempfile.TemporaryDirectory() as tmp:
            src,out = Path(tmp)/"sealed",Path(tmp)/"results"
            run(src,prepare(src,domains=("pilot",),seed=17),out)
            _,digest = register(out)
            with self.assertRaises(ValueError):
                check(out,"changed")
            report = check(out,digest)
            self.assertFalse(report["eligible"])
            self.assertIn("provider_usage",report["formal_blockers"])
            file = out/"trials-C.jsonl"
            rows = [json.loads(x) for x in file.read_text().splitlines()]
            row = next(x for x in rows if x["arm"]=="A")
            row["input_tokens"] += 1
            file.write_text("\n".join(map(json.dumps,rows)))
            with self.assertRaisesRegex(ValueError,"baseline"):
                check(out,digest)
            file.write_text("\n".join(map(json.dumps,rows[:-1])))
            self.assertEqual(check(out,digest)["incomplete"],["C"])

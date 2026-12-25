from collections import Counter
import os
from unittest.mock import patch
import unittest

from scripts.evaluate_memory import synthetic
from .evaluation import Case, Label, Plan, SCENARIOS, Trace, Trial, evaluate


def measured_fixture():
    # Invented observations exercise the pass branch only, never enter a real release report.
    cases = []
    for i in range(120):
        name = str(i)
        scenario = SCENARIOS[i%8]
        targets = ["gold"] if scenario in ("relevant","corrected") else []
        cases.append(Case(case=name,group=name,scenario=scenario,input_hash=name,
                          team="single" if i%2 else "parallel",
                          labels=[Label(query="q",relevant=targets,forbidden=["closed"])]))
    plan = Plan(experiment="fixture",split="locked",model="test",snapshot="test",strategy="test",
                scorer="test",token_source="provider",tokenizer="test",seed=5,repeats=1,
                token_limit=500,timeout_ms=1000,cases=cases)
    digest = plan.fingerprint()
    rows = []
    for case in cases:
        for arm in 'AB':
            ids = case.labels[0].relevant if arm=='B' else []
            rows.append(Trial(plan_hash=digest,case=case.case,repeat=0,arm=arm,
                              passed=bool(ids) or not case.labels[0].relevant,outcome="completed",
                              input_tokens=100+10*len(ids),output_tokens=10,calls=1,elapsed_ms=20,
                              boundary_events=0,traces=[Trace(query='q',candidates=ids,selected=ids,
                                                            sent=ids,memory_tokens=10*len(ids),retrieval_ms=1)]))
    return plan,rows


class EvaluationTest(unittest.TestCase):
    def test_paired_temporary_database(self):
        with patch.dict(os.environ,ODELE_DB="/nonexistent/no-personal-data.db",ODELE_MEMORY_MODE="auto"):
            plan,rows = synthetic(repeats=2)
        report = evaluate(plan,rows,registered=plan.fingerprint())
        self.assertEqual(report["quality"]["pairs"],40)
        self.assertEqual(report["quality"]["groups"],10)
        self.assertEqual(report["quality"]["cells"],dict(both=20,B_only=4,A_only=0,neither=16))
        self.assertFalse(report["eligible"])
        self.assertEqual(report["usage"]["A"]["memory"],0)
        self.assertGreater(report["usage"]["B"]["memory"],0)
        self.assertEqual(report["retrieval"]["recall_at_3"],1)
        self.assertAlmostEqual(report["retrieval"]["precision"],2/3)
        self.assertAlmostEqual(report["retrieval"]["delivery_recall"],2/3)
        self.assertAlmostEqual(report["retrieval"]["empty_injection"],1/7)
        self.assertEqual(report["boundary_events"],0)
        self.assertEqual(set(report["retrieval"]["diagnostics"]),{"irrelevant","not_packed"})
        self.assertEqual(Counter(x.arm for x in rows),dict(A=40,B=40))
        self.assertIn("locked",report["blockers"])

    def test_registration_and_passing_gate(self):
        plan,rows = measured_fixture()
        registered = plan.fingerprint()
        self.assertEqual(evaluate(plan,rows)["blockers"],["registered"])
        report = evaluate(plan,rows,registered=registered)
        self.assertTrue(report["eligible"])
        self.assertEqual(report["quality"]["delta"],0.25)
        self.assertGreater(report["quality"]["ci95"][0],0.02)
        with self.assertRaises(ValueError):
            evaluate(plan.model_copy(update={"token_limit":800}),rows,registered=registered)

    def test_partial_duplicate_infra_and_invalid_scope(self):
        p,rows = measured_fixture()
        with self.assertRaises(ValueError):
            evaluate(p,rows+rows[:1])
        report = evaluate(p,rows[:-1])
        self.assertIsNone(report["cost_ratio"])
        self.assertEqual(report["quality"]["missing"],[["119",0]])
        rows[-1].outcome = "infra"
        self.assertFalse(evaluate(p,rows)["checks"]["complete"])
        rows[1].traces[0].candidates.append("closed")
        self.assertEqual(evaluate(p,rows)["boundary_events"],1)
        rows[1].traces[0].sent.append("unknown")
        with self.assertRaises(ValueError):
            evaluate(p,rows)

    def test_regression_timeout_and_failed_cost(self):
        p,rows = measured_fixture()
        for i in (1,2,4):
            b = rows[i*2+1]
            b.elapsed_ms = 1500
            b.input_tokens = 600
            b.output_tokens = 120
            b.calls = 3
            b.outcome = "timeout"
        report = evaluate(p,rows,registered=p.fingerprint())
        self.assertEqual(report["quality"]["cells"]["A_only"],3)
        self.assertEqual(report["quality"]["regression_rate"],3/120)
        self.assertEqual(report["usage"]["B"]["calls"],126)
        self.assertEqual(report["usage"]["B"]["total"],120*110+300+3*610)
        self.assertEqual(report["quality"]["pairs"],120)
        self.assertEqual(report["boundary_events"],3)
        self.assertIn("regression",report["blockers"])

    def test_insufficient_evidence(self):
        plan,_ = measured_fixture()
        report = evaluate(plan,[])
        self.assertFalse(report["eligible"])
        self.assertIsNone(report["quality"]["pass_A"])
        self.assertIsNone(report["retrieval"]["recall_at_3"])
        self.assertIsNone(report["retrieval"]["precision"])
        self.assertIsNone(report["retrieval"]["empty_injection"])
        self.assertIsNone(report["cost_ratio"])

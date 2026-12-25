import json
from pathlib import Path
import unittest
from unittest.mock import patch

from scripts.memory_bundle import sha, verify
from scripts.review_population import Population, compare_population, review
from scripts.check_memory_release import strategies
from .context import Match, parse_card
from .contracts import Entry
from .exposure import V4, exposure
from .repositories.base import encode
from .test_evaluation import measured_fixture


class FrequencyTest(unittest.TestCase):
    def test_lossless_card(self):
        for key,conditions in [("order",{"branch":"east"}),("a\tb",{}),
                               ("模型",{"flag":True}),("key",{"flag":"true"}),
                               ('"key"',{"x":1,"k v":"a=b\n\u2028"})]:
            body = 'check "ID"\t\n\x85\u2028\u2029第二行'
            item = Entry("rid","lesson",body,encode(conditions),("s",),"keyword")
            match = Match(key,item,1,())
            line = match.render(3,positional=True)
            self.assertEqual(len(line.splitlines()),1)
            self.assertEqual(parse_card(line),{"ref":3,"lesson":key,"claim":body,"if":conditions})
            self.assertEqual(parse_card(match.render(3))["claim"],body)

    def test_dilution_and_suppression(self):
        plan,rows = measured_fixture()
        old = [t.model_copy(deep=True) for t in rows]
        for trial in old:
            trial.input_tokens = 90
        new = [t.model_copy(deep=True) for t in old]
        for trial in new:
            if trial.traces[0].sent:
                trial.input_tokens += 15
        def metrics():
            return exposure(plan,dict(B=old,C=new))
        self.assertTrue(metrics()["checks"]["injected_cost"])
        self.assertFalse(metrics()["checks"]["repeated_coverage"])
        new[1].input_tokens += 1
        report = metrics()
        self.assertTrue(report["slices"]["all"]["within_limit"])
        self.assertFalse(report["checks"]["injected_cost"])
        new[1].traces[0].sent = []
        report = metrics()
        self.assertTrue(report["checks"]["injected_cost"])
        self.assertFalse(report["checks"]["union_cost"])
        self.assertFalse(report["checks"]["delivery_preserved"])

    def test_strategies(self):
        self.assertEqual(strategies(V4),dict(A="none",B="p1-text-v3",C=V4))
        self.assertEqual(strategies("p1-text-v3")["B"],"p1-text-v2")
        with self.assertRaises(ValueError):
            strategies("unregistered")

    def test_population_missing_scenario(self):
        plan,_ = measured_fixture()
        ref = Population(window="test",team={"single":2},scenario={"other":2},queries={"1":2})
        output = compare_population(plan,ref)["comparison"]
        self.assertEqual(output["scenario"]["missing"],["other"])
        self.assertEqual(output["scenario"]["total_variation"],1)
        self.assertEqual(output["queries"]["total_variation"],0)
        ref.team["single"] = 1
        with self.assertRaises(ValueError):
            compare_population(plan,ref)

    def test_offline_recheck(self):
        root = Path(__file__).resolve().parents[2]/"docs/design/memory-frequency-sample"
        manifest = (root/"manifest.json").read_bytes()
        summary = json.loads((root/"report.json").read_text())
        self.assertEqual(sha(manifest),summary["seal"])
        self.assertEqual(summary["seal"],"07bc87f85814ee58e6cfe44a7b7cb2f8776da0316c4d0c7bc1d2768170b59f32")
        for arm,digest in json.loads(manifest)["plans"].items():
            self.assertEqual(sha((root/"bundle"/f"plan-{arm}.json").read_bytes()),digest)
        profile = review(root/"bundle",root/"registry.json",json.loads(manifest)["pin"])
        self.assertEqual(profile,json.loads((root/"profile.json").read_text()))
        self.assertEqual(profile["tails"]["all"]["tasks"]["over_15"],0)
        self.assertEqual(profile["tails"]["short"]["calls"]["over_15"],22)
        with patch("socket.socket.connect",side_effect=AssertionError("no provider calls")):
            entry,gate = verify(root/"bundle",root/"registry.json",json.loads(manifest)["pin"])
        self.assertEqual(entry.mode,"drill")
        self.assertEqual(gate,summary["gate"])
        self.assertTrue(all(gate["exposure"]["checks"].values()))
        self.assertEqual(gate["candidate"],V4)
        self.assertFalse(gate["eligible"])
        self.assertFalse(summary["release"]["ready"])

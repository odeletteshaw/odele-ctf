import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.memory_holdout import prepare
from scripts.retest_memory import retest
from .evaluation import Plan, Trial, evaluate


class RetestTest(unittest.TestCase):
    @patch.dict(os.environ,ODELE_MEMORY_MODE="auto",ODELE_DB="/nonexistent/no-personal-data.db")
    def test_sealed_three_way_replay(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source,output = root/"sealed",root/"output"
            lock = prepare(source,None,topics=("workshop",),seed=13)
            with self.assertRaises(ValueError):
                retest(source,"unknown",output)
            summary = retest(source,lock,output)
            self.assertEqual(summary["runs"],36)
            self.assertEqual(summary["slices"]["weak"]["C"]["sent"],0)
            self.assertGreater(summary["slices"]["weak"]["B"]["sent"],0)
            self.assertEqual(summary["slices"]["hard_limit"]["C"]["sent"],0)
            for arm in "BC":
                plan = Plan.model_validate_json((output/f"plan-{arm}.json").read_bytes())
                rows = [Trial.model_validate_json(x) for x in (output/f"trials-{arm}.jsonl").read_text().splitlines()]
                report = evaluate(plan,rows,registered=plan.fingerprint())
                self.assertEqual(json.loads((output/f"report-{arm}.json").read_text()),report)
                self.assertFalse(report["eligible"])
                self.assertEqual(report["boundary_events"],0)
                self.assertEqual(report["quality"]["groups"],1)
            (source/"answers.json").write_text("{}")
            with self.assertRaisesRegex(ValueError,"file changed"):
                retest(source,lock,root/"edited")

"""Verify the offline P1.6C archive without executing any held task."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import shutil

from scripts.memory_business import (ZERO, FILES, check_freeze, diagnostics, initialize,
                                     drill_policy, Plan, sha, encode)
from scripts.memory_bundle import verify, lock

ROOT = Path(__file__).resolve().parents[2]/"docs/design/memory-business-sample"
FROZEN = ROOT/"frozen"
SEAL = "7596e0069d93dbc312d0dd61fd129b1d748d15c1d5b44004bf423764dac871ff"


class BusinessTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)
        raw = (FROZEN/"manifest.json").read_bytes()
        self.assertEqual(sha(raw),SEAL)
        self.manifest = json.loads(raw)

    def test_archive_boundaries(self):
        self.assertEqual(self.manifest["authorization"],ZERO)
        self.assertEqual(sha(encode(self.manifest["sources"]).encode()),self.manifest["build"])
        groups,hashes = set(),set()
        for part in ("drill","reserved"):
            folder = FROZEN/part
            for name in FILES:
                self.assertEqual(sha((folder/name).read_bytes()),self.manifest["files"][part+"/"+name])
            policy = json.loads((folder/"policy.json").read_text())
            self.assertEqual(policy["authorization"],ZERO)
            self.assertEqual(policy["simulation"] is None,part=="reserved")
            plan = Plan.model_validate_json((folder/"locked/plan-C.json").read_bytes())
            self.assertEqual(len(plan.cases),132)
            self.assertEqual(sum(len(c.labels) for c in plan.cases),402)
            self.assertEqual(sum(len(c.labels)==16 for c in plan.cases),12)
            for c in plan.cases:
                self.assertNotIn(c.group,groups)
                self.assertNotIn(c.input_hash,hashes)
                groups.add(c.group)
                hashes.add(c.input_hash)

    def test_policy_tampering(self):
        root = self.tmp/"copy"
        shutil.copytree(FROZEN,root)
        import tokenizers
        with patch("scripts.memory_business.build_id",return_value=self.manifest["build"]), \
             patch("scripts.memory_business.inventory",return_value=self.manifest["sources"]), \
             patch.object(tokenizers,"__version__",self.manifest["tokenizers"]):
            check_freeze(root,SEAL)
            (root/"reserved/policy.json").write_text("{}")
            with self.assertRaisesRegex(ValueError,"changed"):
                check_freeze(root,SEAL)

    def test_reserved_cannot_start(self):
        folder = FROZEN/"reserved"
        registry = self.tmp/"registry"
        registry.write_bytes((folder/"registry.json").read_bytes())
        registry.chmod(0o600)
        with self.assertRaisesRegex(ValueError,"closed"):
            initialize(folder/"locked",registry,sha(registry.read_bytes()),drill_policy(),self.tmp/"vault")
        self.assertFalse((self.tmp/"vault").exists())
        plan = Plan.model_validate_json((folder/"locked/plan-C.json").read_bytes())
        with self.assertRaisesRegex(ValueError,"simulation"):
            lock(plan,(folder/"exclusions.jsonl").read_bytes(),self.tmp/"formal")

    def test_drill_reconciliation(self):
        result = ROOT/"results"
        report = json.loads((result/"report.json").read_text())
        self.assertEqual(report["seal"],SEAL)
        bundle = result/"bundle"
        entry,gate = verify(bundle,result/"registry.json",self.manifest["files"]["drill/registry.json"])
        self.assertEqual(entry.mode,"drill")
        self.assertFalse(gate["eligible"])
        self.assertEqual(set(gate["formal_blockers"]),{"locked","provider_usage"})
        self.assertTrue(all(gate["checks"].values()))
        self.assertFalse(report["release"]["ready"])
        self.assertEqual(report["release"]["real_calls"],0)
        plan = Plan.model_validate_json((bundle/"plan-C.json").read_bytes())
        inputs = json.loads((FROZEN/"drill/inputs.json").read_text())
        for c in plan.cases:
            self.assertEqual(sha(encode(inputs[c.case]).encode()),c.input_hash)
        slices = diagnostics(plan,inputs,bundle)
        self.assertEqual(report["slices"],slices)
        self.assertEqual(slices["all"]["C"]["joint_complete"],258)
        self.assertTrue(all(v["within_15_percent"] for v in slices.values()))
        calls = [json.loads(line)["usage"] for line in (bundle/"usage.jsonl").read_text().splitlines()]
        self.assertEqual(len(calls),1206)
        self.assertEqual(report["usage"]["tokens"],sum(c["total_tokens"] for c in calls))
        limits = json.loads((FROZEN/"drill/policy.json").read_text())["simulation"]
        self.assertEqual(report["usage"]["nano"],sum(c["input_tokens"]*limits["input_nano"]+
                         c["output_tokens"]*limits["output_nano"] for c in calls))

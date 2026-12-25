"""P1.8 offline gate tests. All keys and measured responses are synthetic."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.memory_acceptance_drill import drill_policy
from scripts.memory_blind import DESIGN, ZERO, sha, verify, measured_window
from scripts.memory_bundle import Excluded, lock, enroll
from scripts.memory_readiness import entries, VERSION
from scripts.memory_sampling import Ledger, Runner, initialize, scope
from .metering import reconcile_statement
from .test_release import simulated_permit
from .test_evaluation import measured_fixture

ARCHIVE = DESIGN/"memory-readiness-sample"
PIN = "5e956c088685e2a3ba96b2396ca17ebd98ada0a92c2c201f728385a03705f2b2"


class PermitTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        plan,_ = measured_fixture()
        plan.strategy = "p1-text-v3"
        for case in plan.cases:
            case.input_hash = sha(case.case.encode())
        locked,registry = root/"locked",root/"registry"
        excluded = Excluded(group="prior",input_hash=sha(b"prior")).model_dump_json().encode()
        pin = enroll(locked,excluded,lock(plan,excluded,locked),registry)
        self.vault = root/"vault"
        self.policy = drill_policy()
        self.params = locked,registry,pin,self.policy,self.vault
        self.permit = simulated_permit(scope(*self.params),self.vault)

    def test_pre_spend_denials(self):
        with self.assertRaisesRegex(ValueError,"authorization required"):
            initialize(*self.params)
        for permit in (dict(self.permit,votes=self.permit["votes"][:1]),
                       dict(self.permit,evidence=dict(self.permit["evidence"],coverage="0"*64)),
                       dict(self.permit,trust=dict(self.permit["trust"],revoked=[self.permit["votes"][0]["release"]]))):
            with self.assertRaisesRegex(ValueError,"authorization"):
                initialize(*self.params,permit=permit)
        with self.assertRaisesRegex(ValueError,"authorization"):
            initialize(*self.params[:-1],self.vault.parent/"copy",permit=self.permit)
        for name in ("max_tokens","max_calls","max_nano","input_nano","output_nano","expires"):
            policy = self.policy.model_copy(update={name:getattr(self.policy,name)+1})
            with self.assertRaisesRegex(ValueError,"authorization"):
                initialize(*self.params[:3],policy,self.vault,permit=self.permit)
        self.assertFalse(self.vault.exists())

    def test_reopen_and_revoke(self):
        binding = initialize(*self.params,permit=self.permit)
        with self.assertRaises(FileExistsError):
            initialize(*self.params,permit=self.permit)
        ledger = Ledger(self.vault,binding)
        runner = Runner(*self.params[:2],ledger)
        with patch("scripts.memory_sampling.time.time",return_value=self.policy.expires):
            with self.assertRaisesRegex(ValueError,"expired"):
                ledger.export(self.vault.parent/"expired")
        ledger.revoke()
        with self.assertRaisesRegex(ValueError,"revoked"):
            ledger.export(self.vault.parent/"revoked")
        self.assertEqual(runner.ledger.status()["calls"],0)
        ledger.info["policy"]["max_calls"] += 1
        with self.assertRaisesRegex(ValueError,"scope changed"):
            ledger.status()


class ReadinessArchiveTest(unittest.TestCase):
    def test_entry_inventory(self):
        actual = entries()
        self.assertEqual(list(actual.values()).count("excluded"),8)
        self.assertEqual(list(actual.values()).count("tool_free"),1)
        self.assertEqual(list(actual.values()).count("session_task"),6)
        self.assertEqual(list(actual.values()).count("lifecycle_only"),4)
        with patch("scripts.memory_readiness.EXPECTED",{}):
            with self.assertRaisesRegex(ValueError,"worker boundary"):
                entries()

    def test_evidence(self):
        from scripts.memory_sampling import Policy
        root,out = ARCHIVE/"frozen",ARCHIVE/"results"
        raw = (root/"manifest.json").read_bytes()
        self.assertEqual(sha(raw),PIN)
        manifest = json.loads(raw)
        self.assertEqual(manifest["version"],VERSION)
        for name,value in manifest["files"].items():
            self.assertEqual(sha((root/name).read_bytes()),value)
        self.assertEqual(len((root/"exclusions.jsonl").read_bytes().splitlines()),1822)
        report = json.loads((out/"report.json").read_bytes())
        self.assertEqual(report["seal"],PIN)
        # P1.8 predates ordinary session archives. Its frozen manifest must not be rewritten.
        current = {k:v for k,v in entries().items() if v not in ("session_task","lifecycle_only")}
        self.assertEqual(current.pop("backend/manager.py:Manager._prepare_attempt:session.start"),"excluded")
        self.assertEqual(report["coverage"],current)
        self.assertTrue(all(report["sampling"].values()))
        self.assertTrue(report["isolation"]["child_dataset_denied"])
        self.assertFalse(report["isolation"]["os_sandbox_attested"])
        self.assertFalse(report["ready"] or report["live_traffic"])
        self.assertEqual(report["authorization"],ZERO)
        bundle = out/"bundle"
        entry,gate = verify(bundle,root/"registry.json",manifest["files"]["registry.json"])
        self.assertEqual(entry.mode,"drill")
        self.assertFalse(gate["eligible"])
        self.assertTrue(all(gate["checks"].values()))
        release = report["release"]
        self.assertTrue(release["write_preserved"] and release["sticky"])
        self.assertEqual(release["healthy"]["action"],"observe_only")
        policy = Policy.model_validate(json.loads((root/"policy.json").read_bytes())["simulation"])
        self.assertEqual(release["statement"],reconcile_statement((bundle/"usage.jsonl").read_bytes(),
                         (out/"charges.jsonl").read_bytes(),policy))
        observed = measured_window(bundle).model_copy(update={"observed":release["window"]["observed"]})
        self.assertEqual(release["window"],observed.model_dump())

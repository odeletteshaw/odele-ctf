from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from backend.db import SCHEMA
from scripts.memory_acceptance_drill import drill_policy, synthetic_plan
from scripts.memory_bundle import Excluded, enroll, lock, sha
from scripts.memory_canary import Window, issue, recovery_copy, route
from scripts.memory_release import backup_digest
from scripts.memory_sampling import Ledger, Runner, initialize
from scripts.migrate_memory import rehearse


class GovernanceTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder,self.registry = self.root/"plans",self.root/"registry"
        excluded = Excluded(group="dev",input_hash=sha(b"dev")).model_dump_json().encode()
        frozen = lock(synthetic_plan(),excluded,self.folder,mode="drill")
        self.pin = enroll(self.folder,excluded,frozen,self.registry)
        self.send = Mock(return_value=dict(id="response",model="offline-drill",
                         usage=dict(prompt_tokens=8,completion_tokens=1,total_tokens=9)))

    def runner(self, **kwargs):
        policy = drill_policy().model_copy(update=kwargs)
        vault = self.root/"vault"
        binding = initialize(self.folder,self.registry,self.pin,policy,vault)
        self.ledger = Ledger(vault,binding)
        return Runner(self.folder,self.registry,self.ledger)

    def execute(self,runner,arm="A"):
        def adapter(strategy,task,invoke):
            invoke(10,2,self.send)
            return dict(passed=True,outcome="completed",boundary_events=0,traces=[])
        return runner.execute("case0",0,arm,b"offline-drill-input-0",adapter)

    def test_executor_build_drift(self):
        self.runner()
        with patch("scripts.memory_sampling.build_id",return_value="0"*64):
            with self.assertRaisesRegex(ValueError,"build changed"):
                Runner(self.folder,self.registry,self.ledger)
        self.assertEqual(self.ledger.status()["calls"],0)

    def test_cost_reserved_before_send(self):
        runner = self.runner(max_nano=13999)
        with self.assertRaisesRegex(ValueError,"limit"):
            self.execute(runner)
        self.send.assert_not_called()
        self.assertEqual(self.ledger.status()["calls"],0)

    def test_caps_survive_restart(self):
        runner = self.runner(max_calls=1,max_tokens=12,max_nano=14000)
        self.execute(runner)
        self.assertEqual(self.ledger.status()["nano"],10000)
        reopened = Ledger(self.ledger.vault,self.ledger.binding)
        runner = Runner(self.folder,self.registry,reopened)
        with self.assertRaisesRegex(ValueError,"already"):
            self.execute(runner)
        with self.assertRaisesRegex(ValueError,"limit"):
            self.execute(runner,"B")
        self.send.assert_called_once()

    def test_timeout_and_concurrent_dispatch(self):
        runner = self.runner()
        def timeout(*args):
            with self.assertRaisesRegex(ValueError,"busy"):
                self.execute(Runner(self.folder,self.registry,self.ledger),"B")
            raise TimeoutError
        self.send.side_effect = timeout
        with self.assertRaises(TimeoutError):
            self.execute(runner)
        ledger = Ledger(self.ledger.vault,self.ledger.binding)
        self.assertEqual(ledger.status()["nano"],14000)
        self.assertTrue(ledger.status()["pending"])
        with self.assertRaisesRegex(ValueError,"unresolved"):
            ledger.export(self.root/"raw")
        self.send.assert_called_once()

    def test_unsafe_permissions_and_tampering(self):
        self.registry.chmod(0o644)
        with self.assertRaises(ValueError):
            self.runner()
        self.registry.chmod(0o600)
        runner = self.runner()
        with self.assertRaises(ValueError):
            Ledger(self.ledger.vault,"0"*64)
        self.registry.write_bytes(self.registry.read_bytes()+b" ")
        with self.assertRaises(ValueError):
            self.execute(runner)
        self.send.assert_not_called()

    def test_expiration_and_token_limit(self):
        runner = self.runner(max_tokens=11)
        with patch("scripts.memory_sampling.time.time",return_value=self.ledger.policy.expires):
            with self.assertRaisesRegex(ValueError,"expired"):
                self.execute(runner)
        with self.assertRaisesRegex(ValueError,"limit"):
            self.execute(runner)
        self.send.assert_not_called()

    def test_oversized_receipt_freezes_sampling(self):
        runner = self.runner()
        self.send.return_value["usage"] = dict(prompt_tokens=11,completion_tokens=1,total_tokens=12)
        with self.assertRaisesRegex(ValueError,"exceeded"):
            self.execute(runner)
        self.assertTrue(self.ledger.status()["pending"])
        with self.assertRaisesRegex(ValueError,"busy"):
            self.execute(runner,"C")

    def test_revocation(self):
        runner = self.runner()
        self.ledger.revoke()
        with self.assertRaisesRegex(ValueError,"revoked"):
            self.execute(runner)
        self.send.assert_not_called()

    def test_monitor_limits(self):
        w = Window(release="r",project="p",sequence=2,observed=100,pairs=100,baseline_tokens=100,
                   candidate_tokens=115,errors=1,regressions=2,boundary_events=0,invalid_memory=0,
                   inconsistent=False)
        self.assertIsNone(issue(w,drill_policy(),(1,90),100))
        for field,value,reason in [("errors",2,"errors"),("regressions",3,"quality"),
                ("boundary_events",1,"unsafe_memory"),("invalid_memory",1,"unsafe_memory"),
                ("sequence",3,"telemetry_gap"),("observed",101,"telemetry_gap"),
                ("pairs",99,"incomplete"),("candidate_tokens",116,"cost")]:
            self.assertEqual(issue(w.model_copy(update={field:value}),drill_policy(),(1,90),100),reason)

    @patch("scripts.memory_canary.approved",return_value=True)
    def test_recover_after_writes(self,approval):
        self.runner()
        old,current,out = [self.root/name for name in ("old","current","restored")]
        with closing(sqlite3.connect(old)) as db:
            db.executescript(SCHEMA)
        result = rehearse(old,current)
        ticket = dict(release="r",project="p",strategy="p1-text-v3",mode="drill",scope="one-project-canary",
                      sampling=dict(binding=self.ledger.binding),registry_pin=self.pin,
                      backup=backup_digest(old),candidate=dict(source=result["source_id"]))
        with self.assertRaises(ValueError):
            recovery_copy(self.ledger,ticket,current,old,out)
        with closing(sqlite3.connect(current)) as db:
            db.executescript("INSERT INTO sessions(id) VALUES(77);")
        w = Window(release="r",project="p",sequence=1,observed=int(time.time()),pairs=0,
                   baseline_tokens=0,candidate_tokens=0,errors=0,regressions=0,boundary_events=0,
                   invalid_memory=0,inconsistent=True)
        stopped = route(self.ledger,ticket,None,None,"p",w)
        self.assertEqual(stopped["action"],"freeze_and_recover")
        self.assertEqual(recovery_copy(self.ledger,ticket,current,old,out),"recovery")
        with closing(sqlite3.connect(out)) as db:
            self.assertEqual(db.execute("SELECT id FROM sessions").fetchall(),[(77,)])

from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch

from scripts.memory_acceptance_drill import run, simulate, synthetic_plan
from scripts.memory_bundle import Excluded, Registry, enroll, lock, pack, sha, start_sample, verify


class BundleTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.locked = self.root/"locked"
        self.registry = self.root/"registry.json"
        self.raw = self.root/"events.jsonl"
        self.bundle = self.root/"bundle"
        self.plan = synthetic_plan()
        self.exclusions = Excluded(group="prior",input_hash=sha(b"prior")).model_dump_json().encode()

    def freeze(self):
        return lock(self.plan,self.exclusions,self.locked,mode="drill")

    def sample(self):
        pin = enroll(self.locked,self.exclusions,self.freeze(),self.registry)
        simulate(self.locked,self.registry,self.raw)
        return pin

    def test_offline_flow(self):
        with patch("socket.socket.connect",side_effect=AssertionError("network forbidden")):
            report = run(self.root)
        self.assertFalse(report["ready"])
        self.assertEqual(report["approval_checks"],dict(unsigned=False,single=False,dual=True))
        self.assertEqual(report["totals"]["C"]["calls"],121)
        self.assertEqual(report["totals"]["A"]["calls"],120)

    def test_independence(self):
        with self.assertRaises(ValueError):
            lock(self.plan,self.exclusions,self.locked)
        case = self.plan.cases[0]
        for group,h in [(case.group,sha(b"other")),("prior",case.input_hash)]:
            self.exclusions = Excluded(group=group,input_hash=h).model_dump_json().encode()
            with self.assertRaisesRegex(ValueError,"overlap"):
                self.freeze()
        self.exclusions = Excluded(group="prior",input_hash=sha(b"prior")).model_dump_json().encode()
        self.plan.cases[2].input_hash = case.input_hash
        with self.assertRaisesRegex(ValueError,"overlap"):
            self.freeze()
        self.plan.cases = self.plan.cases[:1]
        with self.assertRaisesRegex(ValueError,"insufficient"):
            self.freeze()

    def test_lock_and_registration(self):
        seal = self.freeze()
        with self.assertRaises(ValueError):
            enroll(self.locked,self.exclusions+b"\n",seal,self.registry)
        with self.assertRaises(ValueError):
            enroll(self.locked,self.exclusions,seal,self.locked/"receipt")
        for a in "BC":
            p = self.locked/f"plan-{a}.json"
            p.write_text(p.read_text().replace('"seed":43','"seed":42'))
        with self.assertRaises(ValueError):
            enroll(self.locked,self.exclusions,seal,self.registry)
        self.assertFalse(self.registry.exists())

    def test_early_late_and_replay(self):
        pin = self.sample()
        entry = Registry.model_validate_json(self.registry.read_bytes())
        with self.assertRaises(FileExistsError):
            enroll(self.locked,self.exclusions,sha((self.locked/"lock.json").read_bytes()),self.registry)
        with self.assertRaises(ValueError):
            start_sample(entry,self.plan.cases[0],0,"A",b"wrong task")
        lines = self.raw.read_text().splitlines()
        for key,value in (("started_ns",entry.registered_ns),("started_ns",10**22),
                          ("challenge","0"*64),("input_hash","0"*64)):
            row = json.loads(lines[0])
            row[key] = value
            self.raw.write_text("\n".join([json.dumps(row),*lines[1:]]))
            with self.assertRaises(ValueError):
                pack(self.locked,self.registry,pin,self.raw,self.bundle)
            self.assertFalse(self.bundle.exists())

    def test_integrity_and_atomic_output(self):
        pin = self.sample()
        lines = self.raw.read_text().splitlines()
        retry = json.loads(lines[2])
        retry["receipts"].pop()
        for rows in (lines[1:], lines+[lines[0]], [*lines[:2],json.dumps(retry),*lines[3:]]):
            self.raw.write_text("\n".join(rows))
            with self.assertRaises(ValueError):
                pack(self.locked,self.registry,pin,self.raw,self.bundle)
            self.assertFalse(self.bundle.exists())
        self.raw.write_text("\n".join(lines))
        pack(self.locked,self.registry,pin,self.raw,self.bundle)
        with self.assertRaises(FileExistsError):
            pack(self.locked,self.registry,pin,self.raw,self.bundle)
        with self.assertRaises(ValueError):
            verify(self.bundle,self.registry,"0"*64)
        stamp = self.bundle/"timing.jsonl"
        stamp.write_text(stamp.read_text().splitlines()[0])
        with self.assertRaises(ValueError):
            verify(self.bundle,self.registry,pin)

"""Replay evidence and exercise the trusted Worker protocol without any model API."""
from dataclasses import fields
import gzip
import json
from pathlib import Path
import tempfile
import unittest

from backend.memory.context import byte_estimate
from backend.memory.metering import reconcile_statement
from backend.memory.task_worker import Task, task_worker
from backend.worker import worker_main
from scripts.memory_blind import (DESIGN, ZERO, Plan, Policy, encode, execute, measured_window,
                                  model, scoring, sha, verify)

ROOT = DESIGN/"memory-blind-sample"
PIN = "fb1d906a6430a8ce70648c0b15397b0d8fc5b1a79908047ce50984d5e8781d2c"


class Fake:
    count = staticmethod(byte_estimate)

    def send(self,text):
        return dict(model="offline-drill",answer=model(text))


class BlindTest(unittest.TestCase):
    def setUp(self):
        self.root = ROOT/"frozen"
        self.out = ROOT/"results"
        self.policy = Policy.model_validate(json.loads((self.root/"policy.json").read_bytes())["simulation"])
        self.statement = (self.out/"charges.jsonl").read_bytes()
        self.calls = (self.out/"bundle/usage.jsonl").read_bytes()

    def test_commitment(self):
        data = (self.root/"manifest.json").read_bytes()
        self.assertEqual(sha(data),PIN)
        frozen = json.loads(data)
        self.assertEqual(frozen["authorization"],ZERO)
        for path,digest in frozen["files"].items():
            self.assertEqual(sha((self.root/path).read_bytes()),digest)
        self.assertEqual((self.root/"started").read_text().split()[0],PIN)
        plan = Plan.model_validate_json((self.root/"locked/plan-C.json").read_bytes())
        prior = [json.loads(s) for s in (self.root/"exclusions.jsonl").read_bytes().splitlines()]
        self.assertEqual(len(prior),1690)
        for key in ("group","input_hash"):
            self.assertTrue({getattr(c,key) for c in plan.cases}.isdisjoint(r[key] for r in prior))
        entry,gate = verify(self.out/"bundle",self.root/"registry.json",frozen["files"]["registry.json"])
        self.assertEqual(entry.mode,"drill")
        self.assertFalse(gate["eligible"])
        self.assertTrue(all(gate["checks"].values()))
        report = json.loads((self.out/"report.json").read_bytes())
        self.assertEqual(report["seal"],PIN)
        release = report["release"]
        self.assertFalse(release["ready"])
        self.assertEqual(release["statement"],reconcile_statement(self.calls,self.statement,self.policy))
        w = measured_window(self.out/"bundle")
        self.assertEqual(w.model_copy(update={"observed":release["window"]["observed"]}).model_dump(),
                         release["window"])
        self.assertEqual(release["healthy"]["action"],"observe_only")
        self.assertTrue(release["sticky"] and release["write_preserved"])

    def test_bad_exports(self):
        lines = self.statement.splitlines()
        for rows in (lines[1:],lines+lines[:1],lines[:1]+lines[:-1]):
            with self.assertRaises(ValueError):
                reconcile_statement(self.calls,b"\n".join(rows),self.policy)
        for key,value in (("currency","other"),("nano",0),("cached_input",0),("model","other")):
            charge = json.loads(lines[0])
            target = charge if key in charge else charge["usage"]
            target[key] = value
            with self.assertRaises(ValueError):
                reconcile_statement(self.calls,b"\n".join([encode(charge).encode(),*lines[1:]]),self.policy)
        reverse = reconcile_statement(self.calls,b"\n".join(reversed(lines)),self.policy)
        self.assertEqual(reverse["calls"],1206)

    def test_blind_boundary(self):
        self.assertEqual({f.name for f in fields(Task)},{"node","query","prompt","budget"})
        with self.assertRaises(ValueError):
            worker_main({"kind":"custom"},None,None,tool_free=())
        with self.assertRaises(ValueError):
            worker_main({},None,None,tool_free=(),preference_review=())
        with scoring({"opaque":[{"value":1}]}) as score:
            self.assertTrue(score("opaque",[{"value":1}]))
            self.assertFalse(score("opaque",[{"value":True}]))

    def test_worker_batch(self):
        # Reuse a development fixture only.
        folder = DESIGN/"memory-business-sample/frozen/drill"
        plan = Plan.model_validate_json((folder/"locked/plan-C.json").read_bytes())
        case = next(c for c in plan.cases if c.scenario=="batch")
        task = json.loads((folder/"inputs.json").read_bytes())[case.case]
        with tempfile.TemporaryDirectory() as tmp, task_worker(Fake()) as submit:
            db = Path(tmp)/"fixture.db"
            db.write_bytes(gzip.decompress((folder/"snapshot.db.gz").read_bytes()))
            actual,traces = execute(db,case.group,task,"p1-text-v4",byte_estimate,
                                    lambda n,m,send:send("offline-drill",n,m),submit=submit)
            self.assertEqual(actual,json.loads((folder/"answers.json").read_bytes())[case.case])
            self.assertEqual([len(t.sent) for t in traces],[3]*4)

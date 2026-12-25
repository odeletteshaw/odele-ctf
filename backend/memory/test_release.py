"""Invented trials and temporary keys for gate tests only."""
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from backend.db import SCHEMA
from scripts.check_memory_release import check
from scripts.memory_release import preflight
from scripts.memory_canary import Window, route
from scripts.memory_bundle import Excluded, enroll, lock, pack, sha
from scripts.memory_sampling import Ledger, Runner, initialize, scope
from scripts.memory_acceptance_drill import drill_policy
from scripts.memory_rollback_drill import drill
from scripts.migrate_memory import rehearse
from scripts.probe_memory_usage import probe
from .authorization import Evidence, commitment
from .metering import Call, Usage, parse_usage
from .release import Trust, Vote, approved
from .test_evaluation import measured_fixture


def simulated_permit(info,vault):
    keys = {r:Ed25519PrivateKey.generate() for r in ("operator","evaluator")}
    evidence = Evidence(entry="tool_free",coverage=sha(b"test coverage"),isolation=sha(b"test isolation"))
    trust = Trust(revoked=[],**{k:v.public_key().public_bytes_raw().hex() for k,v in keys.items()})
    votes = []
    for role,key in keys.items():
        vote = Vote(role=role,release="sample-"+info["registration"],digest=commitment(info,vault,evidence),
                    decision="approve",signature="0"*128,issued=int(time.time()),expires=info["policy"]["expires"])
        votes.append(vote.model_copy(update={"signature":key.sign(vote.payload()).hex()}).model_dump())
    return dict(evidence=evidence.model_dump(),trust=trust.model_dump(),votes=votes)


def bundle(folder):
    plan, rows = measured_fixture()
    plan.strategy = "p1-text-v3"
    for case in plan.cases:
        case.input_hash = sha(case.case.encode())
    excluded = Excluded(group="prior",input_hash=sha(b"prior")).model_dump_json().encode()
    locked,registry,raw = folder/"plans",folder/"receipt.json",folder/"events.jsonl"
    pin = enroll(locked,excluded,lock(plan,excluded,locked),registry)
    vault = folder/"vault"
    params = locked,registry,pin,drill_policy(),vault
    permit = simulated_permit(scope(*params),vault)
    ledger = Ledger(vault,initialize(*params,permit=permit))
    runner = Runner(locked,registry,ledger)
    registration = ledger.info["registration"]
    for i,t in enumerate(rows):
        for arm in ("A" if t.arm=="A" else "BC"):
            def execute(strategy,task,invoke):
                def send(model,max_input,max_output):
                    return dict(id=f"{i}{arm}",model=model,usage=dict(prompt_tokens=t.input_tokens,
                                completion_tokens=t.output_tokens,total_tokens=t.input_tokens+t.output_tokens))
                invoke(t.input_tokens,t.output_tokens,send)
                return t.model_dump(include={"passed","outcome","boundary_events","traces"})
            runner.execute(t.case,t.repeat,arm,t.case.encode(),execute)
    ledger.export(raw)
    pack(locked,registry,pin,raw,folder/"bundle")
    return registration,registry,pin,ledger


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        self.keys = {r:Ed25519PrivateKey.generate() for r in ("operator","evaluator")}
        self.trust = Trust(revoked=[],**{r:k.public_key().public_bytes_raw().hex() for r,k in self.keys.items()})

    def sign(self,digest):
        now = int(time.time())
        for role,key in self.keys.items():
            v = Vote(role=role,digest=digest,release="r1",issued=now,expires=now+600,
                     signature="0"*128,decision="approve")
            yield v.model_copy(update={"signature":key.sign(v.payload()).hex()})

    def test_votes(self):
        h = "a"*64
        a,b = self.sign(h)
        def ok(trust=self.trust,votes=(a,b),now=a.issued+1):
            return approved(trust,votes,"r1",h,now)
        self.assertTrue(ok())
        self.assertFalse(ok(now=a.expires))
        self.assertFalse(ok(now=a.issued-1))
        self.assertFalse(ok(self.trust.model_copy(update={"revoked":["r1"]})))
        self.assertFalse(ok(self.trust.model_copy(update={"operator":self.trust.evaluator})))
        for votes in [[a],[a,a],[a,b,b],[a,b.model_copy(update={"decision":"reject"})],
                      [a,b.model_copy(update={"signature":a.signature})]]:
            self.assertFalse(ok(votes=votes))

    def test_preflight_and_rollback(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            registration,registry,pin,ledger = bundle(folder)
            folder = folder/"bundle"
            old,new = folder/"old.db",folder/"new.db"
            with closing(sqlite3.connect(old)) as db:
                db.executescript(SCHEMA)
            rehearse(old,new)
            missing = preflight(folder,registration,new,old,"demo","r1")
            self.assertEqual(missing["reason"],"registration_required")
            self.assertEqual(preflight(folder,registration,new,old,"demo","r1",registry=registry,
                             pin=pin,ledger=ledger)["reason"],"provider_statement_required")
            statement = folder.parent/"statement"
            with statement.open("w") as out:
                for line in (folder/"usage.jsonl").read_bytes().splitlines():
                    u = Call.model_validate_json(line).usage
                    print(json.dumps(dict(usage=u.model_dump(),currency="USD",
                                         nano=u.input_tokens*1000+u.output_tokens*2000)),file=out)
            billing = dict(statement=statement,statement_pin=sha(statement.read_bytes()))
            def run(project="demo",votes=None):
                return preflight(folder,registration,new,old,project,"r1",trust=self.trust,votes=votes,
                                 registry=registry,pin=pin,ledger=ledger,**billing)
            first = run()
            self.assertEqual(first["reason"],"approval_required")
            self.assertFalse(first["ready"])
            self.assertEqual(first["gate"]["provider_totals"]["A"]["calls"],120)
            votes = list(self.sign(first["digest"]))
            self.assertTrue(run(votes=votes)["ready"])
            self.assertFalse(run("other",votes)["ready"])
            def decision(project="demo", trust=self.trust, window=None):
                return route(ledger,first["ticket"],trust,votes,project,window,
                             acceptance=ledger.info["permit"]["evidence"])
            self.assertEqual(route(ledger,first["ticket"],self.trust,votes,"demo")["action"],"deny")
            self.assertEqual(decision()["action"],"observe_only")
            window = Window(release="r1",project="demo",sequence=1,observed=int(time.time()),
                            pairs=100,baseline_tokens=100,candidate_tokens=115,errors=0,
                            regressions=0,boundary_events=0,invalid_memory=0,inconsistent=False)
            self.assertEqual(decision(window=window)["action"],"canary")
            self.assertEqual(decision("different")["action"],"deny")
            self.assertEqual(decision()["action"],"canary")
            self.assertEqual(decision(trust=self.trust.model_copy(update={"revoked":["r1"]}))["action"],"stop")
            self.assertEqual(decision()["action"],"stop")
            self.assertEqual(run(votes=votes)["reason"],"canary_blocked")
            with closing(sqlite3.connect(new)) as db:
                db.executescript("INSERT INTO sessions(id) VALUES(17);")
            changed = run(votes=votes)
            self.assertFalse(changed["ready"])
            self.assertEqual(changed["reason"],"canary_blocked")
            self.assertEqual(preflight(folder,registration,new,old,"demo","r2",registry=registry,
                                       pin=pin,ledger=ledger,**billing)["ticket"]["rollback"],"recovery")
            # Even a previously signed release cannot pass with an outstanding charge.
            from . import billing as charges, calls
            with closing(sqlite3.connect(new)) as db,db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(calls.DDL)
                charges.ensure(db)
                charges.reserve(db,"attempt:mock","demo",1,20,20,True)
                charges.detach(db,"demo",[("attempt:mock",)])
            with self.assertRaisesRegex(ValueError,"unsettled billing"):
                run(votes=votes)
            with closing(sqlite3.connect(new)) as db,db:
                db.row_factory = sqlite3.Row
                charges._apply(db,"demo",[charges.Bill(charges.charge_id("attempt:mock"),
                               "a"*64,20,1,7)],"b"*64)
            with closing(sqlite3.connect(old)) as db:
                db.executescript("INSERT INTO sessions(id) VALUES(18);")
            with self.assertRaisesRegex(ValueError,"wrong migration backup"):
                run(votes=votes)

    def test_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            reg,_,_,_ = bundle(folder)
            folder = folder/"bundle"
            ledger = folder/"usage.jsonl"
            lines = ledger.read_text().splitlines()
            b = json.loads(lines[1])
            for field,value in [("receipt",b["usage"]["receipt"]),("model","other"),
                                ("input_tokens",91),("cached_input",101)]:
                invalid = json.loads(lines[0])
                invalid["usage"][field] = value
                ledger.write_text("\n".join([json.dumps(invalid),*lines[1:]]))
                with self.assertRaises(ValueError):
                    check(folder,reg)
            for bad in [lines[1:],lines+[lines[0]]]:
                ledger.write_text("\n".join(bad))
                with self.assertRaises(ValueError):
                    check(folder,reg)
            ledger.rename(folder/"withheld")
            self.assertFalse(check(folder,reg)["eligible"])

    def test_retry_cost(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            reg,_,_,_ = bundle(folder)
            folder = folder/"bundle"
            path = folder/"trials-C.jsonl"
            rows = path.read_text().splitlines()
            trial = json.loads(rows[1])
            trial["calls"] += 1
            trial["input_tokens"] += 5
            rows[1] = json.dumps(trial)
            path.write_text("\n".join(rows))
            with self.assertRaises(ValueError):
                check(folder,reg)
            retry = Call(registration=reg,case=trial["case"],repeat=0,arm="C",call=1,
                         usage=Usage(model="test",receipt="0"*64,input_tokens=5,
                                     output_tokens=0,total_tokens=5))
            with (folder/"usage.jsonl").open("a") as out:
                print(retry.model_dump_json(),file=out)
            self.assertEqual(check(folder,reg)["provider_totals"]["C"]["calls"],121)

    def test_offline_probe(self):
        calls = []
        def respond(req):
            calls.append(req)
            return httpx.Response(200,json=dict(id=str(len(calls)),model="test",
                usage=dict(prompt_tokens=10,completion_tokens=1,total_tokens=11,
                           prompt_cache_hit_tokens=3,prompt_cache_miss_tokens=7),
                choices=[dict(message=dict(content="7"))]))
        out = io.StringIO()
        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertTrue(probe(client,"dummy",out))
        self.assertEqual(len(calls),3)
        self.assertNotIn("dummy",out.getvalue())
        self.assertNotIn("apples",out.getvalue())
        response = respond(None).json()
        response["usage"]["prompt_cache_miss_tokens"] = 9
        with self.assertRaises(ValueError):
            parse_usage(response)

    def test_cleanup_fault(self):
        self.assertTrue(drill()["passed"])

"""P1.7 blind simulation. No network adapter, credentials, live DB or production routing."""
import argparse
from contextlib import closing, contextmanager
import multiprocessing as mp
from dataclasses import dataclass
import gzip
import json
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import time
from uuid import uuid4

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

import tokenizers
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from backend.db import SCHEMA
from backend.memory.build import build_id
from backend.memory.evaluation import Plan, Trial
from backend.memory.release import Trust, Vote
from backend.memory.repositories.base import encode
from backend.memory.task_worker import task_worker
from scripts.memory_bundle import Registry, pack, sha, verify
from scripts.memory_business import (DESIGN, FILES, ZERO, diagnostics, execute, freeze_set,
                                     model, prior)
from scripts.memory_canary import Window, route, recovery_copy
from scripts.memory_release import preflight
from scripts.memory_sampling import Ledger, Policy, Runner, initialize
from scripts.migrate_memory import rehearse

VERSION = "P1.7-rc1"


def tokenizer(path):
    tok = tokenizers.Tokenizer.from_file(str(path))
    tok.no_padding()
    tok.no_truncation()
    return tok


@dataclass
class Simulator:
    """The tool-free Worker gets no plan, answer key, scenario, group or arm."""
    tokenizer_file: Path
    statement: Path
    input_rate: int
    output_rate: int

    def count(self,text):
        if not hasattr(self,"tok"):
            self.tok = tokenizer(self.tokenizer_file)
        return len(self.tok.encode(text,add_special_tokens=False).ids)

    def send(self,text):
        answer = model(text)
        n,m = self.count(text),self.count(answer)
        key = uuid4().hex
        # Separate export at the provider boundary, before returning a response.
        charge = dict(currency="USD",nano=n*self.input_rate+m*self.output_rate,
                      usage=dict(model="offline-drill",receipt=sha(key.encode()),input_tokens=n,
                                 output_tokens=m,total_tokens=n+m,cached_input=None))
        with self.statement.open("a") as out:
            print(encode(charge),file=out)
        return dict(model="offline-drill",id=key,answer=answer,
                    usage=dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m))


def judge(channel,answers):
    # No arm, model, project, trace, or plan is sent to this process.
    with channel:
        while True:
            job = channel.recv()
            if job is None:
                return
            nonce,opaque,actual = job
            channel.send((nonce,encode(actual)==encode(answers[opaque])))


@contextmanager
def scoring(answers):
    ctx = mp.get_context("spawn")
    parent,child = ctx.Pipe()
    with parent,child:
        proc = ctx.Process(target=judge,args=(child,answers),daemon=True)
        proc.start()
        child.close()
        try:
            def score(case,actual):
                nonce = uuid4().hex
                parent.send((nonce,case,actual))
                if not parent.poll(10):
                    raise TimeoutError("scoring timeout")
                key,ok = parent.recv()
                if key!=nonce:
                    raise ValueError("mismatched score")
                return ok
            yield score
            parent.send(None)
            proc.join(5)
            if proc.exitcode!=0:
                raise RuntimeError("scorer failed")
        finally:
            if proc.is_alive():
                proc.kill()
            proc.join()
            proc.close()


def manifest(root,version=VERSION):
    return dict(version=version,build=build_id(),authorization=ZERO,tokenizers=tokenizers.__version__,
                files={name:sha((root/name).read_bytes()) for name in FILES})


def prepare(root,path):
    old = DESIGN/"memory-business-sample/frozen"
    excluded = set((old/"reserved/exclusions.jsonl").read_text().splitlines())
    for part in ("drill","reserved"):
        excluded.update(prior(Plan.model_validate_json((old/part/"locked/plan-C.json").read_bytes())))
    freeze_set(root,path,False,excluded,blind=True)
    raw = encode(manifest(root)).encode()
    (root/"manifest.json").write_bytes(raw)
    return sha(raw)


def check(root,pin,version=VERSION):
    raw = (root/"manifest.json").read_bytes()
    if sha(raw)!=pin or raw!=encode(manifest(root,version)).encode():
        raise ValueError("changed blind commitment")
    return json.loads(raw)


def measured_window(bundle):
    arms = {"A":{},"B":{}}
    for line in (bundle/"trials-C.jsonl").read_bytes().splitlines():
        t = Trial.model_validate_json(line)
        rows = arms[t.arm]
        key = (t.case,t.repeat)
        if key in rows:
            raise ValueError("duplicate trial")
        rows[key] = t
    a,c = arms.values()
    if not a or a.keys()!=c.keys():
        raise ValueError("missing paired trial")
    plan = Plan.model_validate_json((bundle/"plan-C.json").read_bytes())
    labels = {(case.case,x.query):set(x.relevant) for case in plan.cases for x in case.labels}
    if set(a)!={(case.case,i) for case in plan.cases for i in range(plan.repeats)}:
        raise ValueError("incomplete canary population")
    invalid = sum(len(set(trace.sent)-labels[t.case,trace.query]) for t in c.values() for trace in t.traces)
    def total(rows):
        return sum(t.input_tokens+t.output_tokens for t in rows.values())
    return Window(release="drill",project="demo",sequence=1,observed=int(time.time())-1,
                  pairs=len(a),baseline_tokens=total(a),candidate_tokens=total(c),
                  regressions=sum(t.passed and not c[k].passed for k,t in a.items()),
                  errors=sum(t.outcome!="completed" for t in c.values()),
                  boundary_events=sum(t.boundary_events for t in c.values()),
                  invalid_memory=invalid,inconsistent=False)


def canary(root,out,ledger,pin,statement_pin):
    bundle = out/"bundle"
    registry = root/"registry.json"
    entry,gate = verify(bundle,registry,pin)
    if entry.mode!="drill" or gate["eligible"]:
        raise ValueError("simulation only")
    if set(gate["formal_blockers"])!={"locked","provider_usage"} or not all(gate["checks"].values()):
        return dict(ready=False,reason="measurement_gate")
    keys = {role:Ed25519PrivateKey.generate() for role in ("operator","evaluator")}
    trust = Trust(revoked=[],**{k:v.public_key().public_bytes_raw().hex() for k,v in keys.items()})
    with tempfile.TemporaryDirectory() as tmp:
        backup,current,restored = (Path(tmp)/x for x in ("base","current","restored"))
        with closing(sqlite3.connect(backup)) as db:
            db.executescript(SCHEMA)
        rehearse(backup,current)

        def authorize(release):
            def assess(votes):
                return preflight(bundle,entry.registration,current,backup,"demo",release,
                                 trust=trust,votes=votes,registry=registry,pin=pin,ledger=ledger,
                                 statement=out/"charges.jsonl",statement_pin=statement_pin)
            unsigned = assess([])
            now = int(time.time())
            votes = []
            for role,key in keys.items():
                v = Vote(role=role,release=release,digest=unsigned["digest"],decision="approve",
                         issued=now,expires=now+600,signature="0"*128)
                votes.append(v.model_copy(update={"signature":key.sign(v.payload()).hex()}))
            single,both = assess(votes[:1]),assess(votes)
            if (any(x["ready"] for x in (unsigned,single,both)) or unsigned["signatures_verified"]
                    or single["signatures_verified"] or not both["signatures_verified"]):
                raise RuntimeError("invalid approval path")
            return both["ticket"],votes

        ticket,votes = authorize("drill")
        window = measured_window(bundle)
        healthy = route(ledger,ticket,trust,votes,"demo",window)
        breach = window.model_copy(update=dict(sequence=2,observed=window.observed+1,
                                     candidate_tokens=window.baseline_tokens*115//100+1))
        stop = route(ledger,ticket,trust,votes,"demo",breach)
        reopened = Ledger(ledger.vault,ledger.binding)
        if (healthy["action"]!="observe_only" or stop["reason"]!="cost" or
                route(reopened,ticket,trust,votes,"demo")!=stop):
            raise RuntimeError("canary did not stop")
        second,votes = authorize("database-drill")
        with closing(sqlite3.connect(current)) as db:
            db.executescript("INSERT INTO sessions(id) VALUES(77);")
        fault = window.model_copy(update=dict(release="database-drill",inconsistent=True))
        freeze = route(ledger,second,trust,votes,"demo",fault)
        if freeze["action"]!="freeze_and_recover":
            raise RuntimeError("database failure ignored")
        recovery = recovery_copy(ledger,second,current,backup,restored)
        with closing(sqlite3.connect(restored)) as db:
            if (recovery!="recovery" or db.execute("SELECT id FROM sessions").fetchall()!=[(77,)]
                    or db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]
                    or db.execute("PRAGMA foreign_key_check").fetchall()):
                raise RuntimeError("recovery failed")
        return dict(ready=False,reason="drill_only",statement=ticket["statement"],
                    approvals=dict(unsigned=False,single=False,dual=True),window=window.model_dump(),
                    healthy=healthy,cost=stop,sticky=True,database=freeze,recovery=recovery,
                    write_preserved=True)


def run(root,seal,path,out,*,authorize=None,version=VERSION):
    frozen = check(root,seal,version)
    plan = Plan.model_validate_json((root/"locked/plan-C.json").read_bytes())
    policy = json.loads((root/"policy.json").read_bytes())
    if (plan.experiment!="business-blind-v1" or plan.split!="synthetic" or plan.model!="offline-drill"
            or plan.tokenizer!=sha(path.read_bytes()) or policy["authorization"]!=ZERO):
        raise ValueError("invalid blind plan")
    limits = Policy.model_validate(policy["simulation"])
    registry = root/"registry.json"
    pin = frozen["files"]["registry.json"]
    inputs = json.loads((root/"inputs.json").read_bytes())
    answers = json.loads((root/"answers.json").read_bytes())
    snapshot = gzip.decompress((root/"snapshot.db.gz").read_bytes())
    if sha(snapshot)!=plan.snapshot:
        raise ValueError("invalid snapshot")
    tok = tokenizer(path)
    def count(text):
        return len(tok.encode(text,add_special_tokens=False).ids)
    out.mkdir(mode=0o700)
    statement = out/"charges.jsonl"
    adapter = Simulator(path,statement,limits.input_nano,limits.output_nano)
    rng = random.Random(plan.seed)
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp)/"vault"
        params = root/"locked",registry,pin,limits,vault
        permit = authorize(*params) if authorize else None
        binding = initialize(*params,permit=permit)
        ledger = Ledger(vault,binding)
        runner = Runner(root/"locked",registry,ledger)
        # Fail closed after any interrupted run. Never resume with a fresh ledger.
        with (root/"started").open("x") as claim:
            print(seal,binding,file=claim)
        with scoring(answers) as score, task_worker(adapter) as submit:
            for case in plan.cases:
                def executor(strategy,raw,invoke):
                    with tempfile.TemporaryDirectory(dir=tmp) as trial:
                        db = Path(trial)/"trial.db"
                        db.write_bytes(snapshot)
                        actual,traces = execute(db,case.group,json.loads(raw),strategy,count,invoke,submit=submit)
                    return dict(outcome="completed",passed=score(case.case,actual),
                                traces=traces,boundary_events=0)
                for arm in rng.sample("ABC",3):
                    runner.execute(case.case,0,arm,encode(inputs[case.case]).encode(),executor)
        check(root,seal,version)
        raw = Path(tmp)/"events"
        ledger.export(raw)
        bundle = out/"bundle"
        gate = pack(root/"locked",registry,pin,raw,bundle)
        statement_pin = sha(statement.read_bytes())
        release = canary(root,out,ledger,pin,statement_pin)
        check(root,seal,version)
        report = dict(version=version,seal=seal,authorization=ZERO,gate=gate,usage=ledger.status(),
                      release=release,slices=diagnostics(plan,inputs,bundle))
        (out/"report.json").write_text(json.dumps(report,indent=2))
        return report


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("prepare","run","check"))
    parser.add_argument("root",type=Path)
    parser.add_argument("--seal")
    parser.add_argument("--tokenizer",type=Path)
    parser.add_argument("--output",type=Path)
    args = parser.parse_args()
    if args.action=="check":
        print(check(args.root,args.seal)["build"])
    elif not args.tokenizer:
        parser.error("local tokenizer required")
    elif args.action=="prepare":
        print(prepare(args.root,args.tokenizer))
    elif args.output:
        result = run(args.root,args.seal,args.tokenizer,args.output)
        print(json.dumps(result["release"],indent=2))
        if result["release"]["reason"]!="drill_only":
            raise SystemExit(2)
    else:
        parser.error("output required")

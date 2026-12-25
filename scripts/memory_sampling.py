"""Private per-registration sampling ledger and synchronous external runner adapter."""
import argparse
from contextlib import closing, contextmanager
import json
import os
from pathlib import Path
import secrets
import sqlite3
import stat
import sys
import tempfile
import time
from typing import Annotated, Literal

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import Field
from backend.memory.build import build_id
from backend.memory.authorization import Evidence, commitment, verify_permit
from backend.memory.release import Trust, Vote
from backend.memory.evaluation import Count, Record, Trace, Trial
from backend.memory.metering import parse_usage
from backend.memory.repositories.base import encode
from scripts.check_memory_release import register
from scripts.memory_bundle import Observation, drill_plan, pack, pinned, sha, start_sample

Positive = Annotated[int, Field(gt=0, le=10**18)]


class Policy(Record, frozen=True):
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    input_nano: Positive
    output_nano: Positive
    max_nano: Positive
    max_tokens: Positive
    max_calls: Positive
    expires: Positive
    window_seconds: Positive
    min_pairs: Positive
    max_error_bps: Count = Field(le=10000)


class Result(Record):
    passed: bool
    outcome: Literal["completed","timeout","error","over_budget","infra"]
    boundary_events: Count
    traces: list[Trace]


def private(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=os.getuid()
            or info.st_mode & 0o077):
        raise ValueError("private single-owner file required")


def scope(folder, registry, pin, policy, vault):
    if vault.resolve().is_relative_to(folder.resolve()) or registry.resolve().is_relative_to(folder.resolve()):
        raise ValueError("external custody required")
    private(registry)
    plans,registration = register(folder)
    entry = pinned(registry,pin,registration)
    if plans["C"].experiment=="business-reserved-v1":
        raise ValueError("reserved set is closed to sampling")
    if entry.mode=="drill" and not drill_plan(plans["C"]):
        raise ValueError("simulation plan required")
    if policy.expires<=time.time():
        raise ValueError("expired policy")
    if entry.mode=="formal" and (plans["C"].split!="locked" or plans["C"].token_source!="provider"
            or plans["C"].model=="offline-drill"):
        raise ValueError("invalid formal plan")
    return dict(build=build_id(),registration=registration,pin=pin,model=plans["C"].model,
                mode=entry.mode,candidate=plans["C"].strategy,policy=policy.model_dump())


def initialize(folder, registry, pin, policy, vault, *, permit=None):
    info = scope(folder,registry,pin,policy,vault)
    info["permit"] = permit
    verify_permit(info,vault,int(time.time()))
    if permit:
        # One spend approval cannot fund a second vault, even after a local reset.
        with (vault.parent/(".claimed-"+info["registration"])).open("x") as claim:
            claim.write(info["pin"])
    return _create_vault(vault,info)


def _create_vault(vault,info):
    vault.mkdir(mode=0o700)
    data = encode(dict(info,instance=secrets.token_hex(32))).encode()
    (vault/"binding.json").write_bytes(data)
    (vault/"binding.json").chmod(0o400)
    path = vault/"ledger.db"
    path.touch(mode=0o600,exist_ok=False)
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE control(binding TEXT PRIMARY KEY, revoked INTEGER DEFAULT 0,
                calls INTEGER DEFAULT 0, tokens INTEGER DEFAULT 0, nano INTEGER DEFAULT 0,
                active TEXT, pending INTEGER DEFAULT 0);
            CREATE TABLE receipts(id TEXT PRIMARY KEY);
            CREATE TABLE events(slot TEXT PRIMARY KEY, observation TEXT NOT NULL);
            CREATE TABLE canary(release TEXT PRIMARY KEY, digest TEXT, seq INTEGER,
                observed INTEGER, stopped TEXT);
        """)
        db.execute("INSERT INTO control(binding) VALUES(?)",(sha(data),))
        db.commit()
    return sha(data)


class Ledger:
    def __init__(self,vault,binding):
        self.vault,self.binding = vault,binding
        self.info = self.read()
        self.policy = Policy.model_validate(self.info["policy"])

    def read(self):
        info = self.vault.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe custody directory")
        for name in ("binding.json","ledger.db"):
            private(self.vault/name)
        data = (self.vault/"binding.json").read_bytes()
        if sha(data)!=self.binding:
            raise ValueError("untrusted binding")
        return json.loads(data)

    @contextmanager
    def transaction(self):
        if self.read()!=self.info or self.policy.model_dump()!=self.info["policy"]:
            raise ValueError("sampling scope changed")
        uri = (self.vault/"ledger.db").resolve().as_uri()+"?mode=rw"
        with closing(sqlite3.connect(uri,uri=True)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("SELECT * FROM control").fetchall()
            if len(rows)!=1 or rows[0]["binding"]!=self.binding:
                raise ValueError("wrong ledger")
            yield db,rows[0]

    def revoke(self):
        with self.transaction() as (db,_):
            db.execute("UPDATE control SET revoked=1")

    def status(self):
        with self.transaction() as (_,row):
            return {k:row[k] for k in ("calls","tokens","nano","revoked","pending")} | dict(
                active=row["active"] is not None,currency=self.policy.currency)

    def check(self,row):
        if row["revoked"] or time.time()>=self.policy.expires:
            raise ValueError("sampling authorization expired or revoked")
        verify_permit(self.info,self.vault,int(time.time()))

    def export(self,path):
        with self.transaction() as (db,row):
            self.check(row)
            if row["active"] or row["pending"]:
                raise ValueError("unresolved sampling attempt")
            with os.fdopen(
                    os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"w") as out:
                for record in db.execute("SELECT observation FROM events ORDER BY rowid"):
                    print(record[0],file=out)
            return dict(binding=self.binding,calls=row["calls"],tokens=row["tokens"],
                        nano=row["nano"],currency=self.policy.currency)


    def dispatch(self,slot,started,receipts,model,token_limit,timeout_ms,max_input,max_output,send):
        ledger,policy = self,self.policy
        if any(type(n) is not int or n<=0 for n in (max_input,max_output)):
            raise ValueError("positive token bounds required")
        tokens = max_input+max_output
        cost = max_input*policy.input_nano+max_output*policy.output_nano
        with ledger.transaction() as (db,row):
            ledger.check(row)
            if row["active"]!=slot or row["pending"]:
                raise ValueError("unresolved dispatch")
            if (row["calls"]>=policy.max_calls or row["tokens"]+tokens>policy.max_tokens
                    or row["nano"]+cost>policy.max_nano
                    or sum(u.total_tokens for u in receipts)+tokens>token_limit
                    or (time.monotonic()-started)*1000>=timeout_ms):
                raise ValueError("dispatch limit reached")
            db.execute("UPDATE control SET calls=calls+1,tokens=tokens+?,nano=nano+?,pending=1",
                       (tokens,cost))
        # An exception after this commit leaves the worst-case reservation in place.
        response = send(model,max_input,max_output)
        u = parse_usage(response)
        if u.model!=model or u.input_tokens>max_input or u.output_tokens>max_output:
            raise ValueError("provider exceeded reserved bounds")
        actual = u.input_tokens*policy.input_nano+u.output_tokens*policy.output_nano
        with ledger.transaction() as (db,row):
            if row["active"]!=slot or not row["pending"]:
                raise ValueError("missing reservation")
            db.execute("INSERT INTO receipts VALUES(?)",(u.receipt,))
            db.execute("UPDATE control SET tokens=tokens-?,nano=nano-?,pending=0",
                       (tokens-u.total_tokens,cost-actual))
            receipts.append(u)
        return response


class Runner:
    """One attempt per slot. Host supplies the scorer and a single-call transport without retries."""
    def __init__(self,folder,registry,ledger):
        self.ledger,self.registry = ledger,registry
        plans,registration = register(folder)
        if ledger.info.get("build")!=build_id():
            raise ValueError("executor build changed")
        if ledger.info["mode"]=="drill" and not drill_plan(plans["C"]):
            raise ValueError("simulation plan required")
        if ledger.info["mode"]=="formal":
            verify_permit(ledger.info,ledger.vault,int(time.time()))
        if ledger.info["registration"]!=registration:
            raise ValueError("unregistered plan")
        self.plan = plans["C"]
        self.arms = dict(A="none",B=plans["B"].strategy,C=plans["C"].strategy)
        self.cases = {c.case:c for c in self.plan.cases}
        self.hashes = {a:p.fingerprint() for a,p in plans.items()}

    def execute(self,case,repeat,arm,canonical_input,executor):
        ledger = self.ledger
        entry = pinned(self.registry,ledger.info["pin"],ledger.info["registration"])
        if case not in self.cases or repeat>=self.plan.repeats:
            raise ValueError("unplanned sample")
        stamp = start_sample(entry,self.cases[case],repeat,arm,canonical_input)
        slot = encode([case,repeat,arm])
        with ledger.transaction() as (db,row):
            ledger.check(row)
            if row["active"] or db.execute("SELECT 1 FROM events WHERE slot=?",(slot,)).fetchone():
                raise ValueError("busy or already sampled")
            db.execute("UPDATE control SET active=?",(slot,))
        started = time.monotonic()
        receipts = []

        def invoke(max_input,max_output,send):
            if ledger.info["mode"]=="formal" and build_id()!=ledger.info["build"]:
                raise ValueError("executor build changed")
            private(self.registry)
            pinned(self.registry,ledger.info["pin"],ledger.info["registration"])
            return ledger.dispatch(slot,started,receipts,self.plan.model,self.plan.token_limit,
                                   self.plan.timeout_ms,max_input,max_output,send)

        result = Result.model_validate(executor(self.arms[arm],canonical_input,invoke))
        trial = Trial(plan_hash=self.hashes["C" if arm=="C" else "B"],case=case,repeat=repeat,
                      arm="A" if arm=="A" else "B",input_tokens=sum(u.input_tokens for u in receipts),
                      output_tokens=sum(u.output_tokens for u in receipts),calls=len(receipts),
                      elapsed_ms=(time.monotonic()-started)*1000,**result.model_dump())
        obs = Observation(**stamp.model_dump(),trial=trial,receipts=receipts)
        with ledger.transaction() as (db,row):
            if row["active"]!=slot or row["pending"]:
                raise ValueError("unresolved dispatch")
            db.execute("INSERT INTO events VALUES(?,?)",(slot,obs.model_dump_json()))
            db.execute("UPDATE control SET active=NULL")
        return trial


def audit(ledger,folder,registry,pin):
    if ledger.vault.resolve().is_relative_to(folder.resolve()) or ledger.info["pin"]!=pin:
        raise ValueError("invalid custody")
    private(registry)
    with tempfile.TemporaryDirectory() as tmp:
        events,copy = Path(tmp)/"events",Path(tmp)/"repacked"
        summary = ledger.export(events)
        gate = pack(folder,registry,pin,events,copy)
        totals = gate["provider_totals" if ledger.info["mode"]=="formal" else "simulated_totals"]
        p = ledger.policy
        calls = sum(x["calls"] for x in totals.values())
        tokens = sum(x["total_tokens"] for x in totals.values())
        nano = sum(x["input_tokens"]*p.input_nano+x["output_tokens"]*p.output_nano for x in totals.values())
        if ((calls,tokens,nano)!=(summary["calls"],summary["tokens"],summary["nano"])
                or calls>p.max_calls or tokens>p.max_tokens or nano>p.max_nano):
            raise ValueError("sampling cost mismatch")
        if any(p.read_bytes()!=(folder/p.name).read_bytes() for p in copy.iterdir()):
            raise ValueError("measurement differs from executor ledger")
        return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action",required=True)
    for name in ("request","init","status","export","revoke"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--vault",type=Path,required=True)
        if name in ("request","init"):
            for field in ("folder","registry","policy"):
                cmd.add_argument("--"+field,type=Path,required=True)
            cmd.add_argument("--pin",required=True)
            for field in ("evidence","trust","votes"):
                cmd.add_argument("--"+field,type=Path)
        else:
            cmd.add_argument("--binding",required=True)
        if name=="export":
            cmd.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    if args.action in ("request","init"):
        policy = Policy.model_validate_json(args.policy.read_bytes())
        params = args.folder,args.registry,args.pin,policy,args.vault
        info = scope(*params)
        if info["mode"]=="formal" or args.action=="request" or args.evidence:
            if not args.evidence:
                raise ValueError("entry and isolation evidence required")
            evidence = Evidence.model_validate_json(args.evidence.read_bytes())
            if args.action=="request":
                return dict(release="sample-"+info["registration"],digest=commitment(info,args.vault,evidence),
                            scope=info,evidence=evidence.model_dump(),vault=str(args.vault.resolve()))
            if not args.trust or not args.votes or any(p.resolve().is_relative_to(args.folder.resolve())
                    for p in (args.trust,args.votes,args.evidence)):
                raise ValueError("external sampling authorization required")
            trust = Trust.model_validate_json(args.trust.read_bytes())
            votes = [Vote.model_validate_json(x) for x in args.votes.read_bytes().splitlines()]
            permit = dict(trust=trust.model_dump(),votes=[v.model_dump() for v in votes],
                          evidence=evidence.model_dump())
        else:
            permit = None
        return dict(binding=initialize(*params,permit=permit))
    ledger = Ledger(args.vault,args.binding)
    if args.action=="export":
        return ledger.export(args.output)
    if args.action=="revoke":
        ledger.revoke()
    return ledger.status()


if __name__=="__main__":
    try:
        print(json.dumps(main()))
    except (ValueError,OSError,sqlite3.Error) as exc:
        print(json.dumps(dict(error=type(exc).__name__)))
        raise SystemExit(2)

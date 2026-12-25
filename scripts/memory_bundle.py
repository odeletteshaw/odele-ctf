"""Offline lock, registration and packaging of externally collected memory measurements."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from typing import Annotated, Literal

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import Field
from backend.memory.evaluation import Count, Id, Plan, Record, SCENARIOS, Trial, evaluate
from backend.memory.metering import Call, Usage, reconcile_calls
from backend.memory.repositories.base import encode
from scripts.check_memory_release import check, register, strategies

Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Arm = Literal["A","B","C"]
PLANS = ("plan-B.json","plan-C.json")


class Excluded(Record):
    group: Id
    input_hash: Hash


class Registry(Record):
    registration: Hash
    exclusions: Hash
    challenge: Hash
    registered_ns: int = Field(gt=0)
    mode: Literal["formal","drill"]


class Stamp(Record):
    challenge: Hash
    started_ns: int = Field(gt=0)
    case: Id
    repeat: Count
    arm: Arm
    input_hash: Hash


class Observation(Stamp):
    trial: Trial
    receipts: list[Usage] = Field(min_length=1)


def sha(data):
    return hashlib.sha256(data).hexdigest()


@contextmanager
def publish(path):
    if path.exists() or path.is_symlink():
        raise FileExistsError(path)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        stage = Path(tmp)/"stage"
        stage.mkdir(mode=0o700)
        yield stage
        if path.exists() or path.is_symlink():
            raise FileExistsError(path)
        stage.rename(path)


def drill_plan(plan):
    return (plan.split=="synthetic" and plan.model=="offline-drill"
            and plan.token_source in ("byte_estimate","tokenizer"))


def validate(plan, exclusions, mode):
    if mode=="formal":
        if plan.experiment in ("business-reserved-v1","business-drill-v1","business-blind-v1"):
            raise ValueError("business simulation cannot authorize production")
        if (plan.split,plan.token_source)!=("locked","provider") or plan.model=="offline-drill":
            raise ValueError("formal plan required")
    elif mode!="drill" or not drill_plan(plan):
        raise ValueError("drill plan required")
    excluded = [Excluded.model_validate_json(x) for x in exclusions.splitlines()]
    groups = {x.group for x in excluded}
    hashes = {x.input_hash for x in excluded}
    if not excluded:
        raise ValueError("missing exclusion population")
    for case in plan.cases:
        row = Excluded(group=case.group,input_hash=case.input_hash)
        if row.group in groups or row.input_hash in hashes:
            raise ValueError("holdout overlaps prior data")
        hashes.add(row.input_hash)
    report = evaluate(plan,[],registered=plan.fingerprint())
    if not report["checks"]["labels"]:
        raise ValueError("invalid labels")
    policy = report["policy"]
    if (len({c.group for c in plan.cases})<policy["min_groups"] or any(
            len({c.group for c in plan.cases if s in (c.team,c.scenario)})<policy["min_groups_per_slice"]
            for s in (*SCENARIOS,"single","parallel"))):
        raise ValueError("insufficient independent groups")


def lock(plan, exclusions, output, *, mode="formal"):
    arms = strategies(plan.strategy)
    validate(plan,exclusions,mode)
    with publish(output) as stage:
        for arm in "BC":
            p = plan.model_copy(update={"strategy":arms[arm]})
            (stage/f"plan-{arm}.json").write_text(p.model_dump_json())
        registration = register(stage)[1]
        manifest = dict(registration=registration,exclusions=sha(exclusions),mode=mode)
        (stage/"lock.json").write_text(encode(manifest))
    return sha(encode(manifest).encode())


def enroll(folder, exclusions, lock_hash, registry):
    if registry.resolve().is_relative_to(folder.resolve()):
        raise ValueError("registry must be external")
    if set(x.name for x in folder.iterdir())!=set(PLANS)|{"lock.json"}:
        raise ValueError("registration requires plans only")
    manifest = (folder/"lock.json").read_bytes()
    if sha(manifest)!=lock_hash:
        raise ValueError("lock mismatch")
    plans,registration = register(folder)
    mode = json.loads(manifest)["mode"]
    if manifest!=encode(dict(registration=registration,exclusions=sha(exclusions),mode=mode)).encode():
        raise ValueError("plans or exclusions changed")
    validate(plans["C"],exclusions,mode)
    entry = Registry(registration=registration,exclusions=sha(exclusions),mode=mode,
                     registered_ns=time.time_ns(),challenge=secrets.token_hex(32))
    data = entry.model_dump_json().encode()
    with os.fdopen(os.open(registry,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),"wb") as f:
        f.write(data)
    return sha(data)


def pinned(path,pin,registration):
    data = path.read_bytes()
    entry = Registry.model_validate_json(data)
    if sha(data)!=pin or entry.registration!=registration or entry.registered_ns>time.time_ns():
        raise ValueError("registration mismatch")
    return entry


def start_sample(entry, case, repeat, arm, canonical_input):
    """Called before dispatch. Only the digest of the actual task leaves the runner."""
    started = time.time_ns()
    if started<=entry.registered_ns or sha(canonical_input)!=case.input_hash:
        raise ValueError("input or registration mismatch")
    return Stamp(challenge=entry.challenge,started_ns=started,case=case.case,repeat=repeat,
                 arm=arm,input_hash=case.input_hash)


def verify(folder,registry,pin):
    if registry.resolve().is_relative_to(folder.resolve()):
        raise ValueError("external registration required")
    plans,registration = register(folder)
    entry = pinned(registry,pin,registration)
    plan = plans["C"]
    inputs = {c.case:c.input_hash for c in plan.cases}
    expected = {(c,n,a) for c in inputs for n in range(plan.repeats) for a in "ABC"}
    now = time.time_ns()
    for line in (folder/"timing.jsonl").read_bytes().splitlines():
        row = Stamp.model_validate_json(line)
        key = row.case,row.repeat,row.arm
        if (key not in expected or row.input_hash!=inputs[row.case] or row.challenge!=entry.challenge
                or not entry.registered_ns<row.started_ns<=now):
            raise ValueError("invalid sampling stamp")
        expected.remove(key)
    if expected:
        raise ValueError("missing sampling stamps")
    gate = check(folder,registration)
    if "comparisons" not in gate:
        raise ValueError("incomplete trials")
    if entry.mode=="drill":
        if not drill_plan(plan):
            raise ValueError("invalid drill plan")
        trials = {a:[Trial.model_validate_json(x) for x in (folder/f"trials-{a}.jsonl").read_bytes().splitlines()]
                  for a in "BC"}
        gate["simulated_totals"] = reconcile_calls(folder/"usage.jsonl",registration,plan.model,trials)
    elif (plan.split!="locked" or plan.model=="offline-drill" or "provider_totals" not in gate):
        raise ValueError("formal evidence missing")
    return entry,gate


def pack(folder,registry,pin,observations,output):
    with publish(output) as stage:
        for name in PLANS:
            (stage/name).write_bytes((folder/name).read_bytes())
        plans,registration = register(stage)
        entry = pinned(registry,pin,registration)
        fingerprints = {a:p.fingerprint() for a,p in plans.items()}
        with (stage/"trials-B.jsonl").open("x") as b, (stage/"trials-C.jsonl").open("x") as c, \
                (stage/"timing.jsonl").open("x") as timing, (stage/"usage.jsonl").open("x") as ledger, \
                observations.open("rb") as source:
            for line in source:
                x = Observation.model_validate_json(line)
                t = x.trial
                target = "C" if x.arm=="C" else "B"
                if ((t.case,t.repeat,t.arm,t.plan_hash)!=(x.case,x.repeat,"A" if x.arm=="A" else "B",
                                                           fingerprints[target]) or x.challenge!=entry.challenge):
                    raise ValueError("trial mismatch")
                for a,out in (("B",b),("C",c)):
                    if x.arm in ("A",a):
                        print(t.model_copy(update={"plan_hash":fingerprints[a]}).model_dump_json(),file=out)
                print(x.model_dump_json(exclude={"trial","receipts"}),file=timing)
                for index,u in enumerate(x.receipts):
                    call = Call(registration=registration,case=x.case,repeat=x.repeat,arm=x.arm,call=index,usage=u)
                    print(call.model_dump_json(),file=ledger)
        _,gate = verify(stage,registry,pin)
    return gate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action",required=True)
    for name,fields in dict(lock="plan exclusions output",register="folder exclusions registry",
                            pack="folder registry observations output",verify="folder registry").items():
        cmd = sub.add_parser(name)
        for field in fields.split():
            cmd.add_argument("--"+field,type=Path,required=True)
        if name!="lock":
            cmd.add_argument("--lock-hash" if name=="register" else "--pin",required=True)
    a = parser.parse_args()
    if a.action=="lock":
        return dict(lock_hash=lock(Plan.model_validate_json(a.plan.read_bytes()),a.exclusions.read_bytes(),a.output))
    if a.action=="register":
        pin = enroll(a.folder,a.exclusions.read_bytes(),a.lock_hash,a.registry)
        plans,registration = register(a.folder)
        return dict(pin=pin,registration=registration,plan_hashes={k:v.fingerprint() for k,v in plans.items()})
    if a.action=="pack":
        return pack(a.folder,a.registry,a.pin,a.observations,a.output)
    return verify(a.folder,a.registry,a.pin)[1]


if __name__=="__main__":
    try:
        result = main()
    except (ValueError,KeyError,TypeError,OSError) as exc:
        result = dict(eligible=False,error=type(exc).__name__)
        # Only return our constant error messages. Validation errors may contain input data.
        if type(exc) is ValueError:
            result["reason"] = str(exc)
    print(json.dumps(result,indent=2))
    if result.get("eligible") is False:
        raise SystemExit(2)

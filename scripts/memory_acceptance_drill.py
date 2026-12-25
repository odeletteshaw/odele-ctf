"""Offline rehearsal. Synthetic data, simulated counts and ephemeral role keys only."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from backend.db import SCHEMA
from backend.memory.evaluation import Case, Label, Plan, SCENARIOS, Trace
from scripts.memory_sampling import Policy, Ledger, Runner, initialize
from scripts.memory_canary import Window, route
from backend.memory.release import Trust, Vote
from scripts.memory_bundle import Excluded, Registry, enroll, lock, pack, sha
from scripts.memory_release import preflight
from scripts.migrate_memory import rehearse


def synthetic_plan():
    cases = []
    for i in range(120):
        scenario = SCENARIOS[i%len(SCENARIOS)]
        gold = ["current"] if scenario in ("relevant","corrected") else []
        cases.append(Case(case=f"case{i}",group=f"group{i}",scenario=scenario,
                          input_hash=sha(f"offline-drill-input-{i}".encode()),
                          team="single" if i%2 else "parallel",
                          labels=[Label(query="q",relevant=gold,forbidden=["closed"])]))
    return Plan(experiment="offline-drill",split="synthetic",model="offline-drill",snapshot="fixture",
                strategy="p1-text-v3",scorer="simulated",token_source="byte_estimate",tokenizer="simulated",
                seed=43,repeats=1,token_limit=500,timeout_ms=1000,cases=cases)


def drill_policy():
    return Policy(currency="USD",input_nano=1000,output_nano=2000,max_nano=50_000_000,
                  max_tokens=45000,max_calls=361,expires=int(time.time())+3600,
                  min_pairs=100,window_seconds=60,max_error_bps=100)


def simulate(folder,registry,output):
    entry = Registry.model_validate_json(registry.read_bytes())
    if entry.mode!="drill":
        raise ValueError("simulation only")
    vault = output.parent/"vault"
    binding = initialize(folder,registry,sha(registry.read_bytes()),drill_policy(),vault)
    ledger = Ledger(vault,binding)
    runner = Runner(folder,registry,ledger)
    for i_case,case in enumerate(runner.plan.cases):
        for arm in "ABC":
            def execute(strategy,task,invoke):
                gold = case.labels[0].relevant
                sent = gold if strategy!="none" else []
                memory = (40 if strategy=="p1-text-v2" else 10)*len(sent)
                attempts = 2 if case.case=="case0" and arm=="C" else 1
                for i in range(attempts):
                    n = 100+memory if i==attempts-1 else 20
                    m = 10 if i==attempts-1 else 0
                    def send(model,max_input,max_output):
                        return dict(id=f"{case.case}/{arm}/{i}",model=model,
                                    usage=dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m))
                    invoke(n,10,send)
                return dict(passed=not gold or bool(sent),outcome="completed",boundary_events=0,
                            traces=[Trace(query="q",candidates=sent,selected=sent,sent=sent,
                                          memory_tokens=memory,retrieval_ms=1)])
            runner.execute(case.case,0,arm,f"offline-drill-input-{i_case}".encode(),execute)
    ledger.export(output)
    return ledger


def run(root):
    folder,registry,raw,bundle = [root/name for name in ("locked","registry.json","events.jsonl","bundle")]
    exclusions = Excluded(group="dev",input_hash=sha(b"development")).model_dump_json().encode()
    locked = lock(synthetic_plan(),exclusions,folder,mode="drill")
    pin = enroll(folder,exclusions,locked,registry)
    entry = Registry.model_validate_json(registry.read_bytes())
    ledger = simulate(folder,registry,raw)
    gate = pack(folder,registry,pin,raw,bundle)
    return exercise_release(root,locked,pin,entry,ledger,gate)


def exercise_release(root,locked,pin,entry,ledger,gate):
    bundle,registry = root/"bundle",root/"registry.json"
    backup,candidate = root/"old.db",root/"candidate.db"
    with closing(sqlite3.connect(backup)) as db:
        db.executescript(SCHEMA)
    rehearse(backup,candidate)
    keys = {r:Ed25519PrivateKey.generate() for r in ("operator","evaluator")}
    trust = Trust(revoked=[],**{r:k.public_key().public_bytes_raw().hex() for r,k in keys.items()})

    def verify_votes(votes):
        return preflight(bundle,entry.registration,candidate,backup,"demo","drill",registry=registry,
                         pin=pin,trust=trust,votes=votes,ledger=ledger)

    first = verify_votes([])
    now = int(time.time())
    votes = []
    for role,key in keys.items():
        v = Vote(role=role,release="drill",digest=first["digest"],decision="approve",
                 issued=now,expires=now+600,signature="0"*128)
        votes.append(v.model_copy(update={"signature":key.sign(v.payload()).hex()}))
    single = verify_votes(votes[:1])
    both = verify_votes(votes)
    if (first["signatures_verified"] or single["signatures_verified"] or not both["signatures_verified"]
            or any(x["ready"] for x in (first,single,both)) or gate["eligible"]):
        raise RuntimeError("unexpected release outcome")
    t = int(time.time())
    healthy = Window(release="drill",project="demo",sequence=1,observed=t-1,pairs=100,
                     baseline_tokens=10000,candidate_tokens=11500,regressions=2,errors=1,
                     boundary_events=0,invalid_memory=0,inconsistent=False)
    cost = healthy.model_copy(update=dict(sequence=2,observed=t,candidate_tokens=11501))
    decision = route(ledger,both["ticket"],trust,votes,"demo",healthy)
    stopped = route(ledger,both["ticket"],trust,votes,"demo",cost)
    reopened = Ledger(ledger.vault,ledger.binding)
    if (decision["action"]!="observe_only" or stopped["reason"]!="cost" or
            route(reopened,both["ticket"],trust,votes,"demo")!=stopped):
        raise RuntimeError("canary stop failed")
    return dict(sampling=ledger.status(),canary=dict(healthy=decision,breach=stopped,sticky=True),
                mode="offline-drill",real_calls=0,ready=False,reason=both["reason"],lock_hash=locked,
                registration=entry.registration,registry_pin=pin,groups=gate["sources"],runs=gate["runs"],
                totals=gate["simulated_totals"],approval_checks=dict(unsigned=False,single=False,dual=True),
                rollback=both["ticket"]["drill"],formal_blockers=gate["formal_blockers"])


if __name__=="__main__":
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(run(Path(tmp)),indent=2))

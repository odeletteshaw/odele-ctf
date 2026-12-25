"""Independent, synthetic table-processing holdout for the cost gate."""
import argparse
from contextlib import closing
from pathlib import Path
import hashlib
import random
import secrets
import sqlite3
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.db import SCHEMA
from backend.memory.evaluation import Case, Label, Plan, SCENARIOS
from backend.memory.longterm import LongTerm
from backend.memory.repositories.base import encode
from backend.memory.transaction import Store
from scripts.evaluate_memory import publish, req
from scripts.memory_holdout import sha
from scripts.migrate_memory import migrate

ARMS = {"A": "none", "B": "p1-text-v2", "C": "p1-text-v3"}
SLICES = (*SCENARIOS, "tight", "combined", "weak", "hard_limit")
FAMILIES = ("range", "average", "positive", "negative", "distinct", "median",
            "first", "last", "peak", "magnitude", "even", "floor")
DOMAINS = ("rainfall", "humidity", "altitude", "transit", "returns", "kilns", "parcels",
           "tickets", "census", "rental", "voltage", "harvest", "temperature", "tides", "invoices")
# Added criteria supplement the frozen P1.4B gates, never replace them.
EXTRA = dict(max_paired_losses_vs_v2=0, max_ratio_vs_off=1.15, min_sources=100,
             count_independent_requests=True)


def oracle(values, action):
    data = sorted(values)
    match action:
        case "range": return data[-1]-data[0]
        case "average": return sum(data)//len(data)
        case "positive": return sum(v>0 for v in data)
        case "negative": return sum(v<0 for v in data)
        case "distinct": return len(set(data))
        case "median": return data[(len(data)-1)//2]
        case "first": return values[0]
        case "last": return values[-1]
        case "peak": return data[-1]
        case "magnitude": return sum(map(abs,data))
        case "even": return sum(v%2==0 for v in data)
        case "floor": return data[0]
        case "sum": return sum(data)
        case _: raise ValueError(action)


def prepare(folder, tokenizer=None, *, seed=None, domains=DOMAINS):
    folder.mkdir(mode=0o700)
    seed = secrets.randbits(52) if seed is None else seed
    rng = random.Random(seed)
    path = folder/"source.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA+"INSERT INTO sessions(id) VALUES(1);")
        migrate(db)
    store = Store(path)
    inputs, answers, aliases, cases = {}, {}, {}, []
    for domain in domains:
        scenes = rng.sample(SLICES, len(SLICES))
        for op, scene in zip(FAMILIES,scenes,strict=True):
            group = f"g{rng.getrandbits(64):016x}"
            records = [[rng.randint(-25,35) for _ in range(rng.randint(4,20))] for _ in range(2)]
            action = rng.choice(("reconcile","tabulate","summarize","review"))
            period = rng.choice(("daily","monthly","annual","hourly"))
            subject = rng.choice(("figures","entries","samples","measurements"))
            phrase = f"{domain} {period} {subject}"
            correct = scene in ("relevant","tight","combined","corrected","hard_limit")
            wrong = rng.choice([x for x in FAMILIES if x!=op])
            mm = LongTerm(store,group)
            mm.save_preference(req(),"format","json",0)
            if scene=="foreign":
                mm = LongTerm(store,"external-"+group)
            cond = {"layout":1 if scene=="mismatch" else 2}
            body = f"{phrase} | {op}"
            if scene=="weak":
                body = f"{domain} print colours | {wrong}"
            elif scene=="empty":
                body = f"archive labels | {wrong}"
            gold, forbidden = [], []
            previous = None
            if scene=="corrected":
                previous,old = publish(mm,f"{phrase} | {wrong}",cond,key="method")
                aliases[old]="previous"
                forbidden.append("previous")
            item,rid = publish(mm,body,cond,previous,key="method")
            aliases[rid]="primary"
            if scene=="conflict":
                _,other = publish(mm,f"{phrase} | {wrong}",{},key="method")
                aliases[other]="opposite"
                forbidden.append("opposite")
            if scene=="revoked":
                mm.revoke(req(),item,1)
            if scene=="deleted":
                mm.cleanup(req(),mm.delete(req(),item,1))
            if scene in ("conflict","foreign","mismatch","revoked","deleted"):
                forbidden.append("primary")
            if correct:
                gold.append("primary")
            if scene=="combined":
                _,other = publish(mm,f"{phrase} | double",cond,key="scale")
                aliases[other]="units"
                gold.append("units")
            # Same underlying source and answers across both team configurations.
            expected = [oracle(xs,op if correct else "sum")*(2 if scene=="combined" else 1)
                        for xs in records]
            for team in ("single","parallel"):
                cid = f"t{rng.getrandbits(64):016x}"
                inputs[cid] = dict(project=group,team=team,records=records,purpose=action,
                                   keywords=phrase.split(),keys=["method","scale"],
                                   allowance={"hard_limit":1,"tight":rng.choice((60,80,100)),
                                              "combined":rng.choice((120,180,300))}.get(scene,600))
                answers[cid] = expected
                cases.append(Case(case=cid,group=group,scenario=scene,team=team,
                    input_hash=hashlib.sha256(encode(inputs[cid]).encode()).hexdigest(),
                    labels=[Label(query=f"p{i}",relevant=gold,forbidden=forbidden)
                            for i in range(1 if team=="single" else 2)]))
    rng.shuffle(cases)
    for name,data in (("inputs",inputs),("answers",answers),("aliases",aliases)):
        (folder/f"{name}.json").write_text(encode(data))
    hashes = {}
    for arm in "BC":
        plan = Plan(experiment="table-cost-v1",split="synthetic",model="table-interpreter-v1",
                    scorer="exact-table-v1",strategy=ARMS[arm],snapshot=sha(path),seed=seed,
                    tokenizer=sha(tokenizer) if tokenizer else "utf8",
                    token_source="tokenizer" if tokenizer else "byte_estimate",repeats=1,
                    token_limit=4096,timeout_ms=10000,cases=cases)
        hashes[arm]=plan.fingerprint()
        (folder/f"plan-{arm}.json").write_text(plan.model_dump_json())
    lock = dict(files={f.name:sha(f) for f in sorted(folder.iterdir())},plans=hashes,arms=ARMS,
                generator=sha(Path(__file__)),extra=EXTRA)
    (folder/"lock.json").write_text(encode(lock))
    return sha(folder/"lock.json")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("--tokenizer",type=Path)
    args=parser.parse_args()
    print(prepare(args.folder,args.tokenizer))

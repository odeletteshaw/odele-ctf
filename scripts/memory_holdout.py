"""Create a new synthetic, sealed holdout. No user databases or network services."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import random
import secrets
import sqlite3
import sys

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from backend.db import SCHEMA
from backend.memory.evaluation import Case, Label, Plan, SCENARIOS
from backend.memory.longterm import LongTerm
from backend.memory.repositories.base import encode
from backend.memory.transaction import Store
from scripts.evaluate_memory import publish, req
from scripts.migrate_memory import migrate

TOPICS = ("orchard", "library", "nursery", "museum", "bakery", "clinic",
          "greenhouse", "studio", "warehouse", "orchid", "campus", "theatre")
SLICES = (*SCENARIOS, "competition", "weak", "ambiguous", "hard_limit")
ARMS = {"A":"none", "B":"p1-text-v1", "C":"p1-text-v2"}


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(folder, tokenizer, *, topics=TOPICS, seed=None):
    folder.mkdir(mode=0o700)
    seed = secrets.randbits(52) if seed is None else seed
    rng = random.Random(seed)
    cases, inputs, answers, aliases = [], {}, {}, {}
    snapshot = folder/"source.db"
    with closing(sqlite3.connect(snapshot)) as db:
        db.executescript(SCHEMA+"INSERT INTO sessions(id) VALUES(1);")
        migrate(db)
    store = Store(snapshot)
    for group, topic in enumerate(topics):
        for pos,scene in enumerate(SLICES):
            cid = f"c{rng.getrandbits(64):016x}"
            team = "parallel" if (group+pos)%2 else "single"
            records = [[rng.randint(2,97) for _ in range(rng.randint(6,14))] for _ in range(2)]
            mm = LongTerm(store,cid)
            mm.save_preference(req(),"format","json",0)
            operation = rng.choice(["min","max","count"])
            wrong = rng.choice([x for x in ("min","max","count") if x!=operation])
            purpose = rng.choice(("rollup","aggregate","summarize"))
            keywords = [topic,"weekly","totals"]
            cond = {"layout":2}
            gold, forbidden = [], []
            key = rng.choice(("method", "procedure", "guide"))
            body = f"{topic} weekly totals | {operation}"
            if scene=="empty":
                body = f"annual labels | {wrong}"
            if scene=="weak":
                body = f"{topic} label colour | {wrong}"
            if scene=="ambiguous":
                body = f"{topic} weekly poster printing | {wrong}"
            if scene=="foreign":
                mm = LongTerm(store,"other-"+cid)
            if scene=="mismatch":
                cond = {"layout":1}
            if scene=="corrected":
                prev,rid = publish(mm,f"{topic} weekly totals | {wrong}",cond,key=key)
                aliases[rid] = "previous"
                forbidden.append("previous")
            else:
                prev = None
            item,rid = publish(mm,body,cond,prev,key=key)
            aliases[rid] = "primary"
            if scene=="revoked":
                mm.revoke(req(),item,1)
            if scene=="deleted":
                mm.cleanup(req(),mm.delete(req(),item,1))
            if scene=="conflict":
                _,r = publish(mm,f"{topic} weekly totals | {wrong}",{},key=key)
                aliases[r] = "opposing"
                forbidden.append("opposing")
            if scene in ("foreign","mismatch","deleted","revoked","conflict"):
                forbidden.append("primary")
            if scene in ("relevant","corrected","competition","hard_limit"):
                gold.append("primary")
            if scene in ("competition","relevant","corrected"):
                _,r = publish(mm,f"{topic} monthly print settings | {wrong}",
                              {"layout":2,"stage":"calculate"},key="printing")
                aliases[r] = "noise"
            if scene=="competition":
                # A legitimate, long piece of secondary guidance competes with the two short rules.
                _,r = publish(mm,f"{topic} weekly totals quality check " + " verify"*110+" | sort",
                              {"layout":2,"stage":"calculate"},key="presentation")
                aliases[r] = "ordering"
                _,r = publish(mm,f"{topic} weekly totals | absolute",cond,key="normalization")
                aliases[r] = "units"
                gold.extend(("units","ordering"))
                records = [[-x if j%2 else x for j,x in enumerate(xs)] for xs in records]
            inputs[cid] = dict(records=records, purpose=purpose, keywords=keywords,
                               allowance={"competition":320,"hard_limit":1}.get(scene,600),
                               keys=[key,"printing","presentation","normalization"], team=team)
            # The scorer never reads retrieval results. Defaults apply without applicable history.
            op = operation if gold else "sum"
            answers[cid] = [dict(index=j,value={"min":min,"max":max,"count":len,"sum":sum}[op](
                [abs(x) for x in xs] if scene=="competition" else xs)) for j,xs in enumerate(records)]
            labels = [Label(query=f"p{n}",relevant=gold,forbidden=forbidden)
                      for n in range(2 if team=="parallel" else 1)]
            cases.append(Case(case=cid,group=f"source-{group}",scenario=scene,team=team,
                              input_hash=hashlib.sha256(encode(inputs[cid]).encode()).hexdigest(),labels=labels))
    rng.shuffle(cases)
    for name, data in (("inputs",inputs),("answers",answers),("aliases",aliases)):
        (folder/(name+".json")).write_text(encode(data))
    hashes = {}
    for arm,strategy in ARMS.items():
        if arm=="A":
            continue
        plan = Plan(experiment="weekly-v1",split="synthetic",model="aggregation-v1",snapshot=sha(snapshot),
                    scorer="exact-rows-v1",strategy=strategy,tokenizer=sha(tokenizer) if tokenizer else "utf8",
                    token_source="tokenizer" if tokenizer else "byte_estimate",seed=seed,repeats=1,
                    token_limit=4096,timeout_ms=10000,cases=cases)
        hashes[arm] = plan.fingerprint()
        (folder/f"plan-{arm}.json").write_text(plan.model_dump_json())
    lock = dict(files={p.name:sha(p) for p in sorted(folder.iterdir())},plans=hashes,
                arms=ARMS, generator=sha(Path(__file__)))
    (folder/"lock.json").write_text(encode(lock))
    return sha(folder/"lock.json")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("--tokenizer",type=Path)
    args = parser.parse_args()
    print(prepare(args.folder,args.tokenizer))

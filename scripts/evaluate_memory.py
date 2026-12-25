"""Offline report-manifest benchmark and scoring of de-identified paired measurements."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from pathlib import Path
import random
import shutil
import sqlite3
import sys
import tempfile
from time import perf_counter
from uuid import uuid4

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.db import SCHEMA
from backend.memory.context import Budget, byte_estimate
from backend.memory.contracts import Proposal, Query, Start, Write
from backend.memory.database import now_ms
from backend.memory.evaluation import Case, Label, Plan, SCENARIOS, Trace, Trial, evaluate
from backend.memory.longterm import LongTerm
from backend.memory.repositories.base import encode
from backend.memory.retrieval import Access, Retrieval
from backend.memory.runtime import RunService
from backend.memory.transaction import Store
from backend.memory.working import Step
from scripts.migrate_memory import migrate

RULE = "For report exports choose the greatest revision per report and volume."
SCENES = (*SCENARIOS, "budget", "lexical_noise")


def req():
    return Write(uuid4().hex,now_ms()+10000,uuid4().hex)


def publish(mm, text, condition, previous=None, key="export"):
    proposal = Proposal("lesson", key, text, encode(condition), ())
    cid = mm.propose_verified(req(), proposal, uuid4().hex, uuid4().hex)
    if previous:
        joint = mm.dispute(req(),cid)["snapshot"]
        item = mm.review(req(),cid,0,"correct",target=previous,version=mm.get(req(),previous).lock_version,joint=joint)
    else:
        item = mm.review(req(),cid,0,"approve")
    with mm.store.read(mm.project,req()) as r:
        rid = r.items.db.execute("SELECT head_revision_id FROM memory_items WHERE item_id=?", (item,)).fetchone()[0]
    return item,rid


def freeze(path):
    with closing(sqlite3.connect(path)) as db:
        db.executescript(SCHEMA + "INSERT INTO sessions(id) VALUES(1);")
        migrate(db)
    store = Store(path)
    aliases = {}
    for scenario in SCENES:
        mm = LongTerm(store,scenario)
        mm.save_preference(req(),"format","json",0)
        if scenario == "foreign":
            mm = LongTerm(store,"external")
        condition = {"template":1 if scenario=="mismatch" else 2}
        text = {"empty":"Keep paper receipts dry.", "corrected":"Use the oldest revision.",
                "lexical_noise":"Use the report cover sheet when printing."}.get(scenario,RULE)
        item,rid = publish(mm,text,condition)
        aliases[rid] = scenario
        if scenario == 'corrected':
            aliases[rid] = 'obsolete'
            _,rid = publish(mm,RULE,condition,item)
            aliases[rid] = scenario
        if scenario == 'revoked':
            mm.revoke(req(),item,1)
        if scenario == 'deleted':
            mm.cleanup(req(),mm.delete(req(),item,1))
        if scenario == 'conflict':
            _,other = publish(mm,"Use the oldest report revision.",{})
            aliases[other] = "conflicting"
    return aliases


def inputs(index):
    # Different source files and ordering. The historical rule contains no target values.
    records = []
    for volume in range(1,3):
        for revision in (1,3,2):
            records.append(dict(report=f"R{index}",volume=volume,revision=revision,
                                source=f"file-{index}-{volume}-{revision}"))
    if index % 2:
        records.sort(key=lambda x:x["revision"])
    return records


def executor(records, rendered):
    """Simple deterministic consumer. Has no access to case labels, expected outputs or arm."""
    cards = [json.loads(line) for line in rendered.splitlines()[1:]]
    use_max = any("greatest revision" in card["claim"] for card in cards if card["kind"]=="lesson")
    result = {}
    for row in records:
        key = row["report"],row["volume"]
        if key not in result or not use_max or result[key]["revision"] < row["revision"]:
            result[key] = row
    return list(result.values())


def oracle(records):
    return [max((r for r in records if (r["report"],r["volume"])==key),key=lambda r:r["revision"])
            for key in sorted({(r["report"],r["volume"]) for r in records})]


def make_plan(snapshot,tokenizer,repeats,seed,strategy="p1-text-v1"):
    cases = []
    for i,scene in enumerate(SCENES):
        gold = [scene] if scene in ("relevant","corrected","budget") else []
        blocked = [scene] if scene in ("mismatch","revoked","deleted","conflict","foreign") else []
        for team in ("single","parallel"):
            labels = [Label(query=f"part{j}",relevant=gold,forbidden=blocked+["obsolete","conflicting"])
                      for j in range(1 if team=="single" else 2)]
            # Single and parallel execution and all repeats of one input share a source group.
            records = inputs(i)
            cases.append(Case(case=scene+"-"+team,group=f"manifest-{i}",scenario=scene,team=team,
                              input_hash=hashlib.sha256(encode(records).encode()).hexdigest(),labels=labels))
    return Plan(experiment="manifest-v1",split="synthetic",model="rule-consumer-v1",snapshot=snapshot,
                scorer="exact-manifest-v1",strategy=strategy,seed=seed,repeats=repeats,
                token_limit=4096,timeout_ms=10000,tokenizer=tokenizer,
                token_source="byte_estimate" if tokenizer=="utf8" else "tokenizer",cases=cases)


def execute(path,case,arm,records,aliases,count,strategy="p1-text-v1"):
    started = perf_counter()
    store = Store(path)
    run = RunService(store,case.scenario).start(req(),Start(case.scenario,1,case.input_hash),
                                               (Step("export","1"),),goal_ref="manifest")
    parts = [records] if case.team=="single" else [
        [r for r in records if r["volume"]==v] for v in (1,2)]
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany("INSERT INTO node_attempts VALUES(?,?,'wave',?,'reader','[]','running')",
                       [(x.query,run,x.query) for x in case.labels])

    def process(j):
        qid = case.labels[j].query
        prompt = encode(dict(task="Export one current row per report and volume",rows=parts[j],template=2))
        budget = Budget(2048,512,count(prompt),64,allowance=1 if case.scenario=="budget" else 600)
        access = Access(case.scenario,qid,Query("manifest","export",(),("report",)),
                        budget, preferences=("format",),lessons=("export",) if arm=="B" else (),
                        conditions=(("template",2),),strategy=strategy)
        before = perf_counter()
        view = Retrieval(store,req(),access,count)
        hits = view.recall(req(),access.query)
        if hits.status=="unavailable":
            raise RuntimeError("retrieval unavailable")
        ctx = view.assemble(req(),hits,budget.available)
        if view.validate_context(req(),ctx)!="send":
            raise RuntimeError("context rejected")
        ms = (perf_counter()-before)*1000
        cards = [json.loads(line) for line in ctx.rendered.splitlines()[1:]]
        candidates = [aliases[e.revision_id] for e in hits.entries if e.kind=="lesson"]
        selected = [aliases[r] for r in ctx.revision_ids if r in aliases]
        sent = [aliases[c["revision"]] for c in cards if c["kind"]=="lesson"]
        result = executor(parts[j],ctx.rendered)
        message = prompt+"\n"+ctx.rendered
        base = "\n".join([prompt,ctx.rendered.splitlines()[0]]+
                         [encode(c) for c in cards if c["kind"]!="lesson"])
        charge = count(message)-count(base) if sent else 0
        trace = Trace(query=qid,candidates=candidates,selected=selected,sent=sent,
                      memory_tokens=charge,retrieval_ms=ms)
        return result,trace,count(message),count(encode(result))

    if case.team=="parallel":
        with ThreadPoolExecutor(2) as pool:
            outputs = list(pool.map(process,range(2)))
    else:
        outputs = [process(0)]
    artifact = [r for part in outputs for r in part[0]]
    return dict(passed=artifact==oracle(records),outcome="completed",
                input_tokens=sum(x[2] for x in outputs),output_tokens=sum(x[3] for x in outputs),
                elapsed_ms=(perf_counter()-started)*1000,calls=len(parts),boundary_events=0,
                traces=[x[1] for x in outputs])


def synthetic(*, repeats=1, seed=41, tokenizer_path=None, strategy="p1-text-v1"):
    count,tokenizer = byte_estimate,"utf8"
    if tokenizer_path:
        from tokenizers import Tokenizer
        tok = Tokenizer.from_file(str(tokenizer_path))
        tok.no_truncation()
        tok.no_padding()
        tokenizer = hashlib.sha256(tokenizer_path.read_bytes()).hexdigest()
        def count(text):
            return len(tok.encode(text,add_special_tokens=False).ids)
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        frozen = root/"snapshot.db"
        aliases = freeze(frozen)
        snapshot = hashlib.sha256(frozen.read_bytes()).hexdigest()
        plan = make_plan(snapshot,tokenizer,repeats,seed,strategy)
        digest = plan.fingerprint()
        trials = []
        rng = random.Random(seed)
        for case in plan.cases:
            for n in range(repeats):
                for arm in rng.sample("AB",2):
                    with tempfile.TemporaryDirectory(dir=root) as work:
                        path = Path(work)/"attempt.db"
                        shutil.copyfile(frozen,path)
                        records = inputs(SCENES.index(case.scenario))
                        result = execute(path,case,arm,records,aliases,count,strategy)
                        trials.append(Trial(plan_hash=digest,case=case.case,arm=arm,repeat=n,**result))
        if snapshot != hashlib.sha256(frozen.read_bytes()).hexdigest():
            raise RuntimeError("evaluation contaminated its snapshot")
        return plan,trials


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokenizer",type=Path,help="Local tokenizer.json, never downloaded")
    parser.add_argument("--strategy",choices=("p1-text-v1","p1-text-v2"))
    parser.add_argument("--repeats",type=int,default=1)
    parser.add_argument("--bundle",type=Path,help="New folder for synthetic inputs and report")
    parser.add_argument("--plan",type=Path)
    parser.add_argument("--trials",type=Path)
    parser.add_argument("--registered",help="Previously recorded plan hash")
    parser.add_argument("--require-pass",action="store_true")
    args = parser.parse_args()
    if args.plan:
        if args.strategy or args.tokenizer or args.bundle or args.repeats!=1:
            parser.error("replay does not accept synthetic options")
        plan = Plan.model_validate_json(args.plan.read_bytes())
        if not args.trials:
            if args.require_pass:
                parser.error("gate needs trials")
            print(plan.fingerprint())
            return
        trials = [Trial.model_validate_json(line) for line in args.trials.read_text().splitlines()]
    else:
        if args.trials or args.registered:
            parser.error("replay requires --plan")
        plan,trials = synthetic(repeats=args.repeats,tokenizer_path=args.tokenizer,strategy=args.strategy or "p1-text-v1")
    report = evaluate(plan,trials,registered=args.registered)
    if args.bundle:
        args.bundle.mkdir(mode=0o700)
        (args.bundle/"plan.json").write_text(plan.model_dump_json(indent=2))
        (args.bundle/"trials.jsonl").write_text(''.join(t.model_dump_json()+'\n' for t in trials))
        (args.bundle/"report.json").write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2))
    if args.require_pass and not report["eligible"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()

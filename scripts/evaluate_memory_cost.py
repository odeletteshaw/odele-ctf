"""Paired cost retest. The main score charges every independent node at full price."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import random
import shutil
import sqlite3
import statistics
import sys
import tempfile
from time import perf_counter

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.memory.context import Budget, byte_estimate
from backend.memory.contracts import Query, Start
from backend.memory.dispatch import shared_block
from backend.memory.evaluation import Plan, Trial, evaluate
from backend.memory.repositories.base import encode
from backend.memory.retrieval import Access, Retrieval
from backend.memory.runtime import RunService
from backend.memory.transaction import Store
from backend.memory.working import Step
from scripts.evaluate_memory import req
from scripts import memory_cost_holdout as dataset
from scripts.memory_holdout import sha


def lesson(card):
    return "lesson" in card or card.get("kind") == "lesson"


def calculate(parts, text):
    # Read only the actual sent payload. The citation map and labels are not inputs.
    operations = dict(range=lambda xs:max(xs)-min(xs), average=lambda xs:int(sum(xs)//len(xs)),
                      positive=lambda xs:len([x for x in xs if x>0]),
                      negative=lambda xs:len([x for x in xs if x<0]),
                      distinct=lambda xs:len(dict.fromkeys(xs)), median=statistics.median_low,
                      first=lambda xs:xs[0],last=lambda xs:xs[-1],peak=max,
                      magnitude=lambda xs:sum(abs(x) for x in xs),
                      even=lambda xs:len([x for x in xs if not x%2]),floor=min)
    op, scale = sum, 1
    for line in text.splitlines()[1:]:
        card = json.loads(line)
        if lesson(card):
            rule = card["claim"].split(" | ")[-1]
            if rule=="double":
                scale = 2
            elif rule in operations:
                op = operations[rule]
    return [op(xs)*scale for xs in parts]


def execute(path, data, strategy, count):
    started = perf_counter()
    project = data["project"]
    store = Store(path)
    run = RunService(store,project).start(req(),Start(project,1,"cost-v1"),
                                          (Step("calculate","1"),),goal_ref="table")
    parts = [[x] for x in data["records"]] if data["team"]=="parallel" else [data["records"]]
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany("INSERT INTO node_attempts VALUES(?,?,'wave',?,'reader','[]','running')",
                       [(f"p{i}",run,f"p{i}") for i in range(len(parts))])

    def process(i):
        q = Query(data["purpose"],"calculate",(),tuple(data["keywords"]))
        prompt = encode(dict(task=q.purpose,keywords=q.keywords,layout=2,rows=parts[i]))
        budget = Budget(2048,512,count(prompt),64,allowance=data["allowance"])
        access = Access(project,f"p{i}",q,budget,preferences=("format",),
                        lessons=tuple(data["keys"]) if strategy!="none" else (),
                        conditions=(("layout",2),),strategy=strategy if strategy!="none" else "p1-text-v2")
        before = perf_counter()
        view = Retrieval(store,req(),access,count)
        hits = view.recall(req(),q)
        ctx = view.assemble(req(),hits,budget.available)
        if view.validate_context(req(),ctx)!="send":
            raise RuntimeError("context failed validation")
        latency = (perf_counter()-before)*1000
        lines = ctx.rendered.splitlines()
        cards = [json.loads(s) for s in lines[1:]]
        if not any(c.get("kind")=="preference" and c["claim"]=="json" for c in cards):
            raise RuntimeError("shared preference absent")
        refs = {c.ref:c.revision_id for c in ctx.citations}
        candidates = [e.revision_id for e in hits.entries if e.kind=="lesson"]
        selected = [r for r in ctx.revision_ids if r in candidates]
        sent = [refs[c["ref"]] if "ref" in c else c["revision"] for c in cards if lesson(c)]
        if selected!=sent:
            raise RuntimeError("reference resolution mismatch")
        message = prompt+"\n"+ctx.rendered
        base = "\n".join([prompt,lines[0]]+[encode(c) for c in cards if not lesson(c)])
        tokens = count(message)
        answer = calculate(parts[i],ctx.rendered)
        output = count(encode(answer))
        history = "\n".join([lines[0]]+[encode(c) for c in cards if lesson(c)]) if sent else ""
        violation = int(tokens+output>budget.window or count(history)>min(600,budget.allowance)
                        or count(ctx.rendered)!=ctx.token_cost)
        trace = dict(query=access.attempt,candidates=candidates,selected=selected,sent=sent,
                     memory_tokens=tokens-count(base),retrieval_ms=latency)
        return answer,trace,tokens,output,violation,view,ctx

    if len(parts)>1:
        with ThreadPoolExecutor(len(parts)) as pool:
            rows = list(pool.map(process,range(len(parts))))
    else:
        rows = [process(0)]
    trial = dict(outcome="completed",input_tokens=sum(x[2] for x in rows),
                 output_tokens=sum(x[3] for x in rows),calls=len(rows),
                 elapsed_ms=(perf_counter()-started)*1000,boundary_events=sum(x[4] for x in rows),
                 traces=[x[1] for x in rows])
    # Separate diagnostic only. Never subtract shared-block savings from trials.
    audit = None
    if strategy=="p1-text-v3" and len(parts)>1 and any(r[1]["sent"] for r in rows):
        block = shared_block(req(),tuple((r[5],r[6]) for r in rows),available_tokens=600)
        if any(calculate(parts[i],block.rendered)!=r[0] for i,r in enumerate(rows)):
            raise RuntimeError("shared dispatch changed the answer")
        audit = [sum(r[6].token_cost for r in rows),count(block.rendered)]
    return [v for r in rows for v in r[0]],trial,audit


def verify(folder, expected, tokenizer):
    if sha(folder/"lock.json")!=expected:
        raise ValueError("unregistered dataset")
    lock = json.loads((folder/"lock.json").read_text())
    if (lock["generator"]!=sha(Path(dataset.__file__)) or lock["arms"]!=dataset.ARMS
            or lock["extra"]!=dataset.EXTRA):
        raise ValueError("sampling or acceptance criteria changed")
    for name,digest in lock["files"].items():
        if sha(folder/name)!=digest:
            raise ValueError("holdout file changed")
    plans = {a:Plan.model_validate_json((folder/f"plan-{a}.json").read_bytes()) for a in "BC"}
    for arm,p in plans.items():
        if (p.fingerprint()!=lock["plans"][arm] or p.snapshot!=lock["files"]["source.db"]
                or p.strategy!=lock["arms"][arm] or p.tokenizer!=(sha(tokenizer) if tokenizer else "utf8")):
            raise ValueError("plan, gate, snapshot or tokenizer changed")
    if plans["B"].model_dump(exclude={"strategy"})!=plans["C"].model_dump(exclude={"strategy"}):
        raise ValueError("different plans")
    return lock,plans


def compare(plan, reports, trials, reuse):
    def success(t):
        return (t.passed and t.outcome=="completed" and t.elapsed_ms<=plan.timeout_ms
                and t.input_tokens+t.output_tokens<=plan.token_limit)

    groups = {c.case:c.group for c in plan.cases}
    slices = {c.case:c.scenario for c in plan.cases}
    cases = {(t.case,t.repeat):{} for t in trials["B"]}
    for arm,rows in trials.items():
        for t in rows:
            pair = cases[t.case,t.repeat]
            if t.arm=="A" and "A" in pair and pair["A"].model_dump(exclude={"plan_hash"}) != t.model_dump(exclude={"plan_hash"}):
                raise ValueError("independent baseline changed across comparisons")
            pair[arm if t.arm=="B" else "A"] = t
    counts,losses,gains = {},[],[]
    for (cid,n),measures in cases.items():
        old,new = measures["B"],measures["C"]
        if success(old)!=success(new):
            (gains if success(new) else losses).append([cid,n])
        for name,t in measures.items():
            data = counts.setdefault(slices[cid],{}).setdefault(name,dict(cases=0,passed=0,tokens=0,sent=0))
            data["cases"] += 1
            data["passed"] += int(success(t))
            data["tokens"] += t.input_tokens+t.output_tokens
            data["sent"] += sum(len(x.sent) for x in t.traces)
    cost = reports["C"]["cost_ratio"]
    checks = dict(no_new_loss=len(losses)<=dataset.EXTRA["max_paired_losses_vs_v2"],
                  cost=cost is not None and cost<=dataset.EXTRA["max_ratio_vs_off"],
                  sources=len(set(groups.values()))>=dataset.EXTRA["min_sources"])
    return dict(sources=len(set(groups.values())),cases=len(cases),runs=3*len(cases),
                checks=checks,eligible=reports["C"]["eligible"] and all(checks.values()),
                formal_blockers=reports["C"]["blockers"],gains=gains,losses=losses,slices=counts,
                shared_block_diagnostic=dict(requests=len(reuse),independent=sum(x for x,_ in reuse),
                                             combined=sum(y for _,y in reuse)))


def run(folder, expected, output, tokenizer=None):
    lock,plans = verify(folder,expected,tokenizer)
    count = byte_estimate
    if tokenizer:
        from tokenizers import Tokenizer
        tok = Tokenizer.from_file(str(tokenizer))
        tok.no_padding()
        tok.no_truncation()
        def count(text):
            return len(tok.encode(text,add_special_tokens=False).ids)
    output.mkdir(mode=0o700)
    inputs = json.loads((folder/"inputs.json").read_text())
    rng = random.Random(plans["C"].seed)
    order = list(inputs)
    rng.shuffle(order)
    results,reuse = {},[]
    for cid in order:
        for a in rng.sample("ABC",3):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)/"trial.db"
                shutil.copyfile(folder/"source.db",path)
                answer,trial,audit = execute(path,inputs[cid],dataset.ARMS[a],count)
                results[cid,a] = answer,trial
                if audit:
                    reuse.append(audit)

    verify(folder,expected,tokenizer)
    answers = json.loads((folder/"answers.json").read_text())
    aliases = json.loads((folder/"aliases.json").read_text())
    with closing(sqlite3.connect((folder/"source.db").resolve().as_uri()+"?mode=ro",uri=True)) as db:
        owners = dict(db.execute("SELECT revision_id,scope_id FROM memory_revisions"))
    for (cid,arm),(answer,trial) in results.items():
        trial["passed"] = answer==answers[cid]
        for trace in trial["traces"]:
            if any(owners[r]!=inputs[cid]["project"] for r in trace["candidates"]):
                trial["boundary_events"] += 1
            for k in ("candidates","selected","sent"):
                trace[k] = [aliases[r] for r in trace[k]]
    reports,trials = {},{}
    shutil.copyfile(folder/"lock.json",output/"lock.json")
    for arm,plan in plans.items():
        digest = plan.fingerprint()
        trials[arm] = [Trial(plan_hash=digest,case=cid,repeat=0,arm="A" if a=="A" else "B",**trial)
                       for (cid,a),(_,trial) in results.items() if a in ("A",arm)]
        reports[arm] = evaluate(plan,trials[arm],registered=lock["plans"][arm])
        shutil.copyfile(folder/f"plan-{arm}.json",output/f"plan-{arm}.json")
        (output/f"trials-{arm}.jsonl").write_text("".join(t.model_dump_json()+"\n" for t in trials[arm]))
        (output/f"report-{arm}.json").write_text(json.dumps(reports[arm],indent=2)+"\n")
    (output/"shared.json").write_text(json.dumps(reuse)+"\n")
    summary = compare(plans["C"],reports,trials,reuse)
    (output/"summary.json").write_text(json.dumps(summary,indent=2)+"\n")
    return summary


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("--registered",required=True)
    parser.add_argument("--tokenizer",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--require-pass",action="store_true")
    args = parser.parse_args()
    summary = run(args.folder,args.registered,args.output,args.tokenizer)
    print(json.dumps({k:v for k,v in summary.items() if k not in ("gains","slices")},indent=2))
    if args.require_pass and not summary["eligible"]:
        raise SystemExit(2)

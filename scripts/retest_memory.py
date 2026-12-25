"""Three-arm offline retest. Each held-out task runs before its answers are opened."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import random
import shutil
import sqlite3
import sys
import tempfile
from time import perf_counter

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from backend.memory.context import Budget, byte_estimate
from backend.memory.contracts import Query, Start
from backend.memory.evaluation import Plan, Trace, Trial, evaluate, paired_ci
from backend.memory.repositories.base import encode
from backend.memory.retrieval import Access, Retrieval
from backend.memory.runtime import RunService
from backend.memory.transaction import Store
from backend.memory.working import Step
from scripts.evaluate_memory import req
from scripts import memory_holdout as holdout


def aggregate(indexed_rows, rendered):
    """Fixed interpreter. No access to scenario, arm, grade or allowed version labels."""
    method = sum
    absolute = False
    for line in rendered.splitlines()[1:]:
        card = json.loads(line)
        if card["kind"] != "lesson":
            continue
        action = card["claim"].split(" | ")[-1]
        if action == "absolute":
            absolute = True
        elif action in ("min","max","count"):
            method = {"min":min,"max":max,"count":len}[action]
    return [dict(index=i,value=method(list(map(abs,xs)) if absolute else xs))
            for i,xs in sorted(indexed_rows)]


def execute(path, cid, data, strategy, count):
    start = perf_counter()
    store = Store(path)
    run = RunService(store,cid).start(req(),Start(cid,1,"weekly-v1"),(Step("calculate","1"),),
                                      goal_ref="weekly")
    parts = [[row] for row in enumerate(data["records"])] if data["team"]=="parallel" else [
        list(enumerate(data["records"]))]
    with closing(sqlite3.connect(path)) as db, db:
        db.executemany("INSERT INTO node_attempts VALUES(?,?,'wave',?,'reader','[]','running')",
                       [(f"p{i}",run,f"p{i}") for i in range(len(parts))])

    def process(j):
        query = Query(data["purpose"],"calculate",(),tuple(data["keywords"]))
        prompt = encode(dict(task=query.purpose,keywords=query.keywords,layout=2,rows=parts[j]))
        budget = Budget(2048,512,count(prompt),64,allowance=data["allowance"])
        access = Access(cid,f"p{j}",query,budget,preferences=("format",),
                        lessons=tuple(data["keys"]) if strategy!="none" else (),
                        conditions=(("layout",2),),strategy=strategy if strategy!="none" else "p1-text-v1")
        before = perf_counter()
        view = Retrieval(store,req(),access,count)
        recalled = view.recall(req(),query)
        ctx = view.assemble(req(),recalled,budget.available)
        if view.validate_context(req(),ctx)!="send":
            raise RuntimeError("context failed validation")
        elapsed = (perf_counter()-before)*1000
        lines = ctx.rendered.splitlines()
        cards = [json.loads(s) for s in lines[1:]]
        if not any(c["kind"]=="preference" and c["claim"]=="json" for c in cards):
            raise RuntimeError("shared preference absent")
        candidates = [e.revision_id for e in recalled.entries if e.kind=="lesson"]
        selected = [rid for rid in ctx.revision_ids if rid in candidates]
        sent = [c["revision"] for c in cards if c["kind"]=="lesson"]
        message = prompt+"\n"+ctx.rendered
        base = "\n".join([prompt,lines[0]]+[encode(c) for c in cards if c["kind"]!="lesson"])
        tokens = count(message)
        artifact = aggregate(parts[j],ctx.rendered)
        output = count(encode(artifact))
        lesson_text = "\n".join([lines[0]]+[encode(c) for c in cards if c["kind"]=="lesson"]) if sent else ""
        violation = int(tokens+output>budget.window or count(lesson_text)>min(600,budget.allowance))
        trace = dict(query=access.attempt,candidates=candidates,selected=selected,sent=sent,
                     memory_tokens=tokens-count(base),retrieval_ms=elapsed)
        return artifact,trace,tokens,output,violation

    if len(parts)>1:
        with ThreadPoolExecutor(len(parts)) as pool:
            results = list(pool.map(process,range(len(parts))))
    else:
        results = [process(0)]
    artifact = [row for result in results for row in result[0]]
    return artifact,dict(outcome="completed",input_tokens=sum(x[2] for x in results),
                         output_tokens=sum(x[3] for x in results),calls=len(results),
                         elapsed_ms=(perf_counter()-start)*1000,boundary_events=sum(x[4] for x in results),
                         traces=[x[1] for x in results])


def verify(folder, expected, tokenizer):
    if holdout.sha(folder/"lock.json")!=expected:
        raise ValueError("unregistered holdout")
    lock = json.loads((folder/"lock.json").read_text())
    if lock["generator"]!=holdout.sha(Path(holdout.__file__)) or lock["arms"]!=holdout.ARMS:
        raise ValueError("holdout definition changed")
    for name,digest in lock["files"].items():
        if holdout.sha(folder/name)!=digest:
            raise ValueError("holdout file changed")
    plans = {a:Plan.model_validate_json((folder/f"plan-{a}.json").read_bytes()) for a in "BC"}
    for a,plan in plans.items():
        if plan.fingerprint()!=lock["plans"][a] or plan.tokenizer!=(holdout.sha(tokenizer) if tokenizer else "utf8"):
            raise ValueError("plan, gate or tokenizer changed")
    if plans["B"].model_dump(exclude={"strategy"})!=plans["C"].model_dump(exclude={"strategy"}):
        raise ValueError("unpaired plans")
    return lock,plans


def retest(folder,expected,output,tokenizer=None):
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
    rng = random.Random(plans["B"].seed)
    results = {}
    order = list(inputs)
    rng.shuffle(order)
    for cid in order:
        for arm in rng.sample("ABC",3):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)/"arm.db"
                shutil.copyfile(folder/"source.db",path)
                results[cid,arm] = execute(path,cid,inputs[cid],holdout.ARMS[arm],count)

    # Don't pass grading information into the executor or retrieval engine.
    verify(folder,expected,tokenizer)
    answers = json.loads((folder/"answers.json").read_text())
    aliases = json.loads((folder/"aliases.json").read_text())
    with closing(sqlite3.connect((folder/"source.db").resolve().as_uri()+"?mode=ro",uri=True)) as db:
        owners = dict(db.execute("SELECT revision_id,scope_id FROM memory_revisions"))
    for (cid,arm),(artifact,result) in results.items():
        result["passed"] = artifact==answers[cid]
        for trace in result["traces"]:
            if any(owners[r]!=cid for r in trace["candidates"]):
                result["boundary_events"] += 1
            for field in ("candidates","selected","sent"):
                trace[field] = [aliases[r] for r in trace[field]]
    summary = dict(lock=expected,arms={},runs=len(results))
    shutil.copyfile(folder/"lock.json",output/"lock.json")
    for arm,plan in plans.items():
        digest = plan.fingerprint()
        trials = [Trial(plan_hash=digest,case=cid,repeat=0,arm="A" if a=="A" else "B",**result)
                  for (cid,a),(_,result) in results.items() if a in ("A",arm)]
        report = evaluate(plan,trials,registered=lock["plans"][arm])
        summary["arms"][arm] = dict(passed=report["quality"]["pass_B"],
            tokens=report["usage"]["B"]["total"],blocked=report["blockers"])
        shutil.copyfile(folder/f"plan-{arm}.json",output/f"plan-{arm}.json")
        (output/f"trials-{arm}.jsonl").write_text("".join(x.model_dump_json()+"\n" for x in trials))
        (output/f"report-{arm}.json").write_text(json.dumps(report,indent=2)+"\n")

    groups,scenes = {},{}
    for c in plans["C"].cases:
        before,after = [results[c.case,a][1] for a in "BC"]
        groups.setdefault(c.group,[]).append(int(after["passed"])-int(before["passed"]))
        scene = scenes.setdefault(c.scenario,{a:dict(passed=0,tokens=0,sent=0,queries=0) for a in "ABC"})
        for arm,s in scene.items():
            trial = results[c.case,arm][1]
            s["passed"] += trial["passed"]
            s["tokens"] += trial["input_tokens"]+trial["output_tokens"]
            s["sent"] += sum(len(x["sent"]) for x in trial["traces"])
            s["queries"] += len(trial["traces"])
    values = [sum(xs)/len(xs) for xs in groups.values()]
    summary.update(delta_C_B=sum(values)/len(values),ci95_C_B=paired_ci(values,plans["C"].seed),slices=scenes)
    (output/"summary.json").write_text(json.dumps(summary,indent=2)+"\n")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("--registered",required=True)
    parser.add_argument("--tokenizer",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--require-pass",action="store_true")
    args = parser.parse_args()
    summary = retest(args.folder,args.registered,args.output,args.tokenizer)
    print(json.dumps(summary["arms"],indent=2))
    if args.require_pass and summary["arms"]["C"]["blocked"]:
        raise SystemExit(2)

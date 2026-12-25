"""Replay P1.4C's already-seen inputs for regression only, outside the new holdout."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from backend.memory.context import Budget
from backend.memory.contracts import Query, Start
from backend.memory.repositories.base import encode
from backend.memory.retrieval import Access, Retrieval
from backend.memory.runtime import RunService
from backend.memory.transaction import Store
from backend.memory.working import Step
from scripts.evaluate_memory import req
from scripts.retest_memory import aggregate, verify


def replay(folder, expected, tokenizer):
    from tokenizers import Tokenizer
    verify(folder,expected,tokenizer)
    tok = Tokenizer.from_file(str(tokenizer))
    tok.no_padding()
    tok.no_truncation()

    def count(text):
        return len(tok.encode(text,add_special_tokens=False).ids)

    inputs = json.loads((folder/"inputs.json").read_text())
    answers = json.loads((folder/"answers.json").read_text())
    results = {}
    for cid,data in inputs.items():
        measures = {}
        for arm in ("none","p1-text-v2","p1-text-v3"):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp)/"trial.db"
                shutil.copyfile(folder/"source.db",path)
                store = Store(path)
                run = RunService(store,cid).start(req(),Start(cid,1,"weekly-v1"),
                                                  (Step("calculate","1"),),goal_ref="weekly")
                rows = list(enumerate(data["records"]))
                parts = [[r] for r in rows] if data["team"]=="parallel" else [rows]
                with closing(sqlite3.connect(path)) as db, db:
                    db.executemany("INSERT INTO node_attempts VALUES(?,?,'wave',?,'reader','[]','running')",
                                   [(f"p{i}",run,f"p{i}") for i in range(len(parts))])

                def execute(i):
                    q = Query(data["purpose"],"calculate",(),tuple(data["keywords"]))
                    prompt = encode(dict(task=q.purpose,keywords=q.keywords,layout=2,rows=parts[i]))
                    b = Budget(2048,512,count(prompt),64,allowance=data["allowance"])
                    access = Access(cid,f"p{i}",q,b,preferences=("format",),conditions=(("layout",2),),
                                    lessons=tuple(data["keys"]) if arm!="none" else (),
                                    strategy=arm if arm!="none" else "p1-text-v2")
                    view = Retrieval(store,req(),access,count)
                    ctx = view.assemble(req(),view.recall(req(),q),b.available)
                    if view.validate_context(req(),ctx)!="send":
                        raise ValueError("invalid context")
                    # Adapt just the parser for the old rule consumer. Measure actual compact text.
                    lines = ctx.rendered.splitlines()
                    for j in range(1,len(lines)):
                        card = json.loads(lines[j])
                        if "lesson" in card:
                            lines[j] = encode(dict(kind="lesson",claim=card["claim"]))
                    result = aggregate(parts[i],"\n".join(lines))
                    return result,count(prompt+"\n"+ctx.rendered)+count(encode(result))

                with ThreadPoolExecutor(len(parts)) as pool:
                    values = list(pool.map(execute,range(len(parts))))
                measures[arm] = dict(passed=[r for v,_ in values for r in v]==answers[cid],
                                     tokens=sum(t for _,t in values))
        results[cid] = measures
    return results


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder",type=Path)
    parser.add_argument("--registered",required=True)
    parser.add_argument("--tokenizer",type=Path,required=True)
    args = parser.parse_args()
    print(json.dumps(replay(args.folder,args.registered,args.tokenizer)))

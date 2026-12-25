"""Opt-in, capped probe with fixed non-sensitive inputs. Never accepts task text or custom URLs."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile

import httpx

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from backend.db import SCHEMA
from backend.memory.context import Budget
from backend.memory.contracts import Query, Start
from backend.memory.longterm import LongTerm
from backend.memory.metering import parse_usage
from backend.memory.retrieval import Access, Retrieval
from backend.memory.runtime import RunService
from backend.memory.transaction import Store
from backend.memory.working import Step
from scripts.evaluate_memory import publish, req
from scripts.migrate_memory import migrate


def prompts():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)/"probe.db"
        with closing(sqlite3.connect(path)) as db:
            db.executescript(SCHEMA+"INSERT INTO sessions(id) VALUES(1);")
            migrate(db)
        store = Store(path)
        publish(LongTerm(store,"demo"), "For fruit totals, sum quantities by fruit.", {}, key="totals")
        run = RunService(store,"demo").start(req(),Start("demo",1,"demo"),(Step("count","1"),),goal_ref="demo")
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("INSERT INTO node_attempts VALUES('a',?,'wave','a','reader','[]','running')",(run,))
        task = "There are 3 apples in box A and 4 apples in box B. Reply with only the total number of apples."
        for arm in "ABC":
            q = Query("totals","count",())
            access = Access("demo","a",q,Budget(2048,64,512,128),
                            lessons=() if arm=="A" else ("totals",),
                            strategy="p1-text-v3" if arm=="C" else "p1-text-v2")
            view = Retrieval(store,req(),access)
            ctx = view.assemble(req(),view.recall(req(),q),access.budget.available)
            if view.validate_context(req(),ctx)!="send" or bool(ctx.rendered)!=(arm!="A"):
                raise ValueError("unexpected probe context")
            yield arm,task+("\n"+ctx.rendered if ctx.rendered else "")


def probe(client, key, output):
    seen = set()
    for arm,task in prompts():
        try:
            response = client.post("https://api.deepseek.com/chat/completions",
                headers={"Authorization":"Bearer "+key},
                json=dict(model="deepseek-chat",messages=[dict(role="user",content=task)],
                          temperature=0,max_tokens=32,stream=False))
            if response.status_code!=200:
                row = dict(arm=arm,error="http",status=response.status_code)
            else:
                body = response.json()
                usage = parse_usage(body)
                if usage.receipt in seen:
                    raise ValueError("duplicate receipt")
                seen.add(usage.receipt)
                row = dict(arm=arm,usage=usage.model_dump(),
                           correct=body["choices"][0]["message"]["content"].strip()=="7")
        except httpx.RequestError as exc:
            row = dict(arm=arm,error=type(exc).__name__)
        except (ValueError,TypeError,KeyError,IndexError,AttributeError):
            row = dict(arm=arm,error="invalid_response")
        print(json.dumps(row),file=output,flush=True)
        if "error" in row:
            return False
    return True


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--send-three",action="store_true",required=True)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    key=os.getenv("DEEPSEEK_API_KEY")
    if not key:
        lines=(Path(__file__).resolve().parents[1]/".env").read_text().splitlines()
        key=next((x.partition("=")[2].strip().strip(chr(34)+chr(39))
                  for x in lines if x.startswith("DEEPSEEK_API_KEY=")),None)
    if not key:
        raise SystemExit("missing provider credential")
    with args.output.open("x") as output, httpx.Client(timeout=30,trust_env=False,follow_redirects=False,
            transport=httpx.HTTPTransport(retries=0,trust_env=False)) as client:
        if not probe(client,key,output):
            raise SystemExit("probe stopped before completion")

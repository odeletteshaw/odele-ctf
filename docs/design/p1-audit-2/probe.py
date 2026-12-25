"""Audit-only reproduction with synthetic reports, isolated SQLite and a local stub."""
import os
os.environ.update(ODELE_DB=":memory:",ODELE_MEMORY_MODE="auto",HF_HUB_OFFLINE="1",
                  DEEPSEEK_API_KEY="",CTF_API_KEY="")
from contextlib import closing
import json
from backend.memory.test_lineage import LineageTest, Q, B, req
from backend.memory.task_worker import Task, task_worker
from backend.memory.ipc import MemoryServer, Policy
from backend.memory.retrieval import Access
from backend.memory.contracts import Node, ConflictError, Start
from backend.memory.formation import Product
from backend.memory.test_formation import report as sample, model
from backend.memory.working import Step
from backend.memory.context import byte_estimate
from backend.memory.calls import report
from backend.memory.build import build_id
from scripts.memory_readiness import entries
from collections import Counter


class Echo:
    count = staticmethod(byte_estimate)

    def send(self,text):
        return dict(model="mock",answer="summary: bluepaper" if "bluepaper" in text else "clean")


def resumed_product():
    t = LineageTest()
    try:
        t.setUp()
        service = t.service
        steps = (Step("a","1"),Step("b","1"))
        rid = service.start(req(),Start("p",1,"1"),steps,goal_ref="reports")
        v = service.advance(req(),rid,1,"a","begin")
        raw = sample("first")
        v = service.advance(req(),rid,v,"a","confirm",product=Product(raw,"field",model(raw)))
        service.finish(req(),rid,v,"interrupted")
        child = service.start(req(),Start("p",1,"1","resume",rid,v),steps,goal_ref="reports")
        v,state = service.snapshot(req(),child)
        v = service.advance(req(),child,v,"b","begin")
        v = service.advance(req(),child,v,"b","confirm","second")
        service.finish(req(),child,v,"completed")
        return dict(inherited=state.progress[0].status,complete=service.snapshot(req(),child)[1].complete,
                    candidates=len(t.m.pending(req())))
    finally:
        t.doCleanups()


def probe():
    t = LineageTest()
    try:
        t.setUp()
        def run(sid,prompt,history=()):
            rid,v = t.start(sid)
            access = Access("p","host",Q,B,preferences=("format",),history=history)
            with MemoryServer(t.store,"p",rid) as server:
                policy = Policy(Node("a","reader"),access)
                # Deliberately mislabel the old reply as fresh to exercise the replay check.
                policy = policy.bind_derived(prompt,history) if history else policy.bind_fresh(prompt)
                peer,grants = server.open_wave(req(),(policy,))
                with closing(peer),task_worker(Echo()) as submit:
                    (answer,trace), = submit(peer,grants,(Task("a",Q,prompt,B.available),),t.invoke,server=server)
                server.finish_wave(req(),(grants[0].attempt,))
            v = t.service.advance(req(),rid,v,"a","confirm","report")
            t.service.finish(req(),rid,v,"completed")
            return rid,answer,trace.sent
        first,summary,sent = run(1,"first")
        assert sent==[t.rid]
        ref = t.service.history_ref(req(),first,"a")
        t.m.revoke(req(),t.item,1)
        blocked = False
        try:
            run(2,"second",(ref,))
        except ConflictError:
            blocked = True
        try:
            _,answer,ids = run(3,summary)
        except ConflictError:
            answer,ids = None,[]
        with t.store.read("p",req()) as r:
            data = report(r.items.db,"p",0,10)
        print(json.dumps(dict(build=build_id(),resumed_product=resumed_product(),entries=dict(Counter(entries().values())),
            registered_blocked=blocked,plain_summary_reached_model=answer==summary,
            last_sent_ids=ids,totals=data["call_totals"],
            outcomes=[[x["outcome"],x["run_status"],x["reconciliation"]] for x in data["calls"]]),indent=2))
    finally:
        t.doCleanups()


if __name__=="__main__":
    probe()

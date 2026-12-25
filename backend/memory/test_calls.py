"""Offline transport receipts. No network, prompts or answers in the statement."""
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import test_lineage as fixture
from .api import memory_router
from .calls import acknowledge
from .client import MemoryClient
from .context import byte_estimate
from .contracts import ConflictError, Node
from .ipc import MemoryServer, Policy
from .retrieval import Access
from .session_cleanup import erase
from .task_worker import Task, task_worker
from .test_api import op
from .test_longterm import req


@dataclass
class Meter:
    ledger: Path
    fault: str = ""
    count = staticmethod(byte_estimate)

    def send(self,text):
        answer = "模拟返回"
        n,m = self.count(text),self.count(answer)
        rid = "same" if self.fault=="duplicate" else uuid4().hex
        usage = dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m,prompt_cache_hit_tokens=1,
                     prompt_cache_miss_tokens=n-1)
        with self.ledger.open("a") as out:
            print(json.dumps([hashlib.sha256(rid.encode()).hexdigest(),n,m]),file=out)
        if self.fault=="count":
            usage.update(completion_tokens=m+1,total_tokens=n+m+1)
        if self.fault=="cache":
            usage["prompt_cache_hit_tokens"] = 2
        return dict(id=rid,model="mock",usage=usage,answer=answer)


class CallTest(unittest.TestCase):
    start = fixture.LineageTest.start
    invoke = fixture.LineageTest.invoke

    def setUp(self):
        fixture.LineageTest.setUp(self)
        self.client = self.open("p")
        self.m.save_preference(req(),"sort","green",0)

    def open(self,project):
        app = FastAPI()
        app.include_router(memory_router(SimpleNamespace(memory_project=project,memory_mode="p1",path=self.db)))
        return self.enterContext(TestClient(app,base_url="http://testserver/api/memory/"))

    def report(self):
        result = self.client.get("feedback")
        self.assertEqual(result.status_code,200,result.text)
        return result.json()

    def batch(self,keys=("a",),fault="",budget=fixture.B.available):
        run,v = self.start(keys=keys)
        policies = tuple(Policy(Node(k,"reader"),Access("p","host",fixture.Q,fixture.B,
            preferences={"a":("format","sort"),"b":("sort",),"c":()}[k])).bind_fresh("private-task-"+k) for k in keys)
        tasks = tuple(Task(k,fixture.Q,"private-task-"+k,budget) for k in keys)
        with MemoryServer(self.store,"p",run) as server:
            peer,grants = server.open_wave(req(),policies)
            with closing(peer),task_worker(Meter(self.log,fault)) as submit:
                rows = submit(peer,grants,tasks,self.invoke,server=server)
            v = server.publish_results(req(),tuple(g.attempt for g in grants),v)
        self.service.finish(req(),run,v,"completed")
        return run,dict(zip(keys,rows,strict=True))

    def test_parallel_reconciliation(self):
        run,rows = self.batch(("a","b","c"))
        report = self.report()
        calls = {c["node_id"]:c for c in report["calls"]}
        self.assertEqual({k:len(c["sent"]) for k,c in calls.items()},{"a":2,"b":1,"c":0})
        self.assertEqual(len({c["request_id"] for c in calls.values()}),3)
        self.assertEqual(len({c["attempt_id"] for c in calls.values()}),3)
        charges = [json.loads(line) for line in self.log.read_text().splitlines()]
        self.assertEqual(sorted(charges),sorted([c["receipt"],c["input_tokens"],c["output_tokens"]]
                                                for c in calls.values()))
        for k,c in calls.items():
            trace = rows[k][1]
            self.assertEqual((c["run_id"],c["node_status"],c["run_status"]),(run,"completed","completed"))
            self.assertEqual(c["result_status"],"confirmed")
            self.assertEqual(c["candidates"],trace.candidates)
            self.assertEqual(c["selected"],trace.selected)
            self.assertEqual([x["revision_id"] for x in c["sent"]],trace.sent)
            self.assertEqual(sum(x["token_cost"] for x in c["sent"]),trace.memory_tokens)
            self.assertEqual(c["input_tokens"]-c["base_tokens"],trace.memory_tokens+int(bool(trace.sent)))
        self.assertEqual(report["call_totals"]["total_tokens"],sum(n+m for _,n,m in charges))
        self.assertEqual(report["call_totals"]["matched"],3)
        self.assertFalse(self.open("other").get("feedback").json()["calls"])
        for text in ("bluepaper","模拟返回","private-task-"):
            self.assertNotIn(text,str(report))
        self.assertEqual(self.client.post("feedback",json=op(run_id=run,kind="missing",
            target_kind="request",target_id=calls["c"]["request_id"])).status_code,200)
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            erase(db,"p",1)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertFalse(self.report()["calls"])

    def test_budget_exclusion(self):
        self.batch(budget=1)
        report = self.report()
        call, = report["calls"]
        self.assertEqual(len(call["candidates"]),2)
        self.assertEqual(call["selected"],[])
        self.assertEqual(call["sent"],[])
        self.assertEqual(report["coverage"],{})
        self.assertEqual(report["call_totals"]["added_tokens"],0)

    def test_feedback_per_version(self):
        run,_ = self.batch()
        data = self.report()
        c, = data["calls"]
        def rate(target,identifier,kind):
            payload = op(run_id=run,target_kind=target,target_id=identifier,kind=kind)
            result = self.client.post("feedback",json=payload)
            self.assertEqual(self.client.post("feedback",json=payload).json(),result.json())
            return result.status_code
        self.assertEqual(rate("request",c["request_id"],"incorrect"),200)
        self.assertEqual(rate("run",run,"verified"),200)
        self.assertEqual(self.report()["coverage"]["sent"]["rated"],0)
        validation = next(x for x in data["reads"] if x["stage"]=="validated")
        self.assertEqual(rate("read",validation["read_id"],"incorrect"),404)
        self.assertIsNotNone(self.m.get(req(),self.item).head)
        target = next(x for x in c["sent"] if x["revision_id"]==self.rid)
        self.assertEqual(rate("read",target["read_id"],"incorrect"),200)
        self.assertIsNone(self.m.get(req(),self.item).head)
        self.assertEqual(self.report()["coverage"]["sent"]["rated"],1)
        self.assertEqual(self.report()["calls"][0]["result_status"],"review")
        self.assertEqual(self.report()["calls"][0]["run_rating"],"verified")

    def test_duplicate_receipt(self):
        with self.assertRaises(ConflictError):
            self.batch(("a","b"),"duplicate")
        report = self.report()
        self.assertEqual([c["reconciliation"] for c in report["calls"]],["duplicate","matched"])
        self.assertEqual(report["coverage"]["sent"]["total"],2)
        self.assertEqual(report["call_totals"]["matched"],1)

    def test_wrong_output(self):
        with self.assertRaises(ConflictError):
            self.batch(fault="count")
        self.assertEqual(self.report()["call_totals"]["conflicts"],1)
        self.assertEqual(self.report()["call_totals"]["total_tokens"],0)

    def test_wrong_cache(self):
        with self.assertRaises(ConflictError):
            self.batch(fault="cache")
        self.assertEqual(self.report()["calls"][0]["outcome"],"discarded")

    def test_ack_retry_and_wrong_attempt(self):
        run,_ = self.start(keys=("a","b"))
        policies = tuple(Policy(Node(k,"reader"),Access("p","host",fixture.Q,fixture.B,
                                                       preferences=("format",))) for k in ("a","b"))
        with MemoryServer(self.store,"p",run) as server:
            peer,grants = server.open_wave(req(),policies)
            with MemoryClient(peer,grants) as client:
                a = client.bind("a")
                ctx = a.assemble(req(),a.recall(req(),fixture.Q),500)
                dispatch = req()
                n = ctx.token_cost+8
                plan = dict(candidates=[self.rid],base=7,prompt=n)
                for _ in range(2):
                    self.assertEqual(a.validate_context(dispatch,ctx,dispatch=plan),"send")
                self.assertEqual(self.report()["call_totals"]["pending"],1)
                self.assertNotIn("sent",self.report()["coverage"])
                response = dict(model="mock",id="test-id",usage=dict(prompt_tokens=n,completion_tokens=2,total_tokens=n+2))
                def ack(g):
                    return acknowledge(server,g,dispatch.request_id,response,"returned",2)
                with self.assertRaises(ConflictError):
                    ack(grants[1])
                self.assertEqual(ack(grants[0]),ack(grants[0]))
                response["id"] = "changed"
                with self.assertRaises(ConflictError):
                    ack(grants[0])
                self.assertEqual(self.report()["coverage"]["sent"]["total"],1)

"""Synthetic reports only. Spawned workers have no model endpoint or tools."""
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
import multiprocessing as mp
import sqlite3
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient

from . import test_lifecycle
from .api import memory_router
from .context import Budget
from .contracts import ConflictError, Proposal, Query, Start
from .formation import Forbidden, Product
from .longterm import LongTerm
from .retrieval import Access, Retrieval
from .runtime import RunService
from .test_api import draft, op
from .test_retrieval import req
from .transaction import Store
from .working import Step


def model(raw):
    report = json.loads(raw)
    return Proposal("fact","field",report["fields"]["field"],
                    json.dumps({"template":report["template"]}),())


def report(name):
    return json.dumps(dict(template=2,fields=dict(field="revision",name=name))).encode()


class FormationTest(unittest.TestCase):
    def setUp(self):
        test_lifecycle.LifecycleTest.setUp(self)
        app = FastAPI()
        app.include_router(memory_router(self.m))
        self.c = self.enterContext(TestClient(app,base_url="http://testserver/api/memory/"))
        self.store = Store(self.path)
        self.mm = LongTerm(self.store,"demo")

    def sql(self,query,*params):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(query,params).fetchall()
            db.commit()
            return rows

    def pending(self):
        return self.c.get("candidates").json()["candidates"]

    def task(self,*names,status="solved"):
        self.s = self.m.new_pending_session({},"reports","misc")
        steps = tuple(Step("node"+str(i),"1") for i in range(len(names)))
        self.run_id = self.m.start_attempt(self.s,{},"new",steps=steps)
        version = 1
        inputs = list(map(report,names))
        with ProcessPoolExecutor(len(names),mp_context=mp.get_context("spawn")) as pool:
            for i,proposal in enumerate(pool.map(model,inputs)):
                key = "node"+str(i)
                advance = self.m.checkpoint_step
                version = advance(self.s,self.run_id,version,key,"begin")
                version = advance(self.s,self.run_id,version,key,"confirm",
                                  product=Product(inputs[i],"field",proposal))
        self.assertFalse(self.pending())
        self.s.state.update(status=status,done=True)
        self.m.save()
        self.m.save()
        self.assertFalse(self.sql("SELECT 1 FROM memory_events WHERE sanitized_json LIKE '%\"product\"%'"))

    def candidate(self,n):
        row, = self.pending()
        self.assertEqual(row["independent_groups"],n)
        self.assertEqual([e["run_id"] for e in row["origins"]],[self.run_id]*n)
        return "candidates/"+row["candidate_id"]

    def reader(self):
        self.sql("INSERT INTO sessions(id) VALUES(999)")
        run = RunService(self.store,"demo").start(req(),Start("demo",999,"v"),(Step("a","1"),),goal_ref="g")
        self.sql("INSERT INTO node_attempts VALUES('reader',?,'wave','a','report','[]','running')",run)
        q = Query("summarize","check",(),())
        a = Access("demo","reader",q,Budget(4096,500,1000,100),facts=("field",),conditions=(("template",2),))
        def read():
            view = Retrieval(self.store,req(),a)
            return view.assemble(req(),view.recall(req(),q),a.budget.available).rendered
        return read

    def test_single(self):
        self.task("first")
        url = self.candidate(1)
        read = self.reader()
        self.assertFalse(read())
        extra = op(expected=0,verified=True,input_group="other",source_ref="review-2")
        result = self.c.post(url+"/evidence",json=extra)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.c.post(url+"/evidence",json=extra).json(),result.json())
        self.assertEqual(self.pending()[0]["independent_groups"],2)
        approve = url+"/decisions"
        self.assertEqual(self.c.post(approve,json=op(expected=0,decision="approve")).status_code,409)
        self.assertEqual(self.c.post(approve,json=op(expected=1,decision="approve",valid_days=2)).status_code,422)
        item = self.c.post(approve,json=op(expected=1,decision="approve",review_days=2,valid_days=5)).json()["result_ref"]
        self.assertFalse(self.pending())
        path = "items/"+item
        rev = self.c.get(path).json()["revisions"][0]
        self.assertEqual(rev["valid_until_ms"]-rev["review_due_ms"],3*86400000)
        self.assertEqual({e["origin"] for e in rev["evidence"]},{"product","owner"})
        self.assertIn("revision",read())
        for i,column in enumerate(("review_due_ms","valid_until_ms"),1):
            self.sql(f"UPDATE memory_revisions SET valid_from_ms=0,{column}=1")
            self.assertFalse(read())
            self.assertIsNone(self.mm.get(req(),item).head)
            response = self.c.post(path+"/renew",json=op(expected=i,verified=True))
            self.assertEqual(response.status_code,200,response.text)
            self.assertIn("revision",read())
        self.sql("UPDATE memory_events SET sanitized_json='{}' WHERE kind='confirm'")
        self.assertFalse(read())
        self.assertIsNone(self.mm.get(req(),item).head)
        self.assertEqual(self.c.post(path+"/renew",json=op(expected=3,verified=True)).status_code,409)

    def test_multiple(self):
        self.task("first","first","other")
        url = self.candidate(2)
        item = self.c.post(url+"/decisions",json=op(expected=0,decision="approve")).json()["result_ref"]
        self.assertIn("revision",self.reader()())
        with self.assertRaises(ConflictError):
            self.m.delete(self.s)
        self.mm.cleanup(req(),self.mm.delete(req(),item,1))
        self.m.delete(self.s)
        self.assertFalse(self.sql("PRAGMA foreign_key_check"))

    def test_atomic_close_retry(self):
        self.sql("""CREATE TRIGGER stop_submit BEFORE INSERT ON memory_candidates
                    BEGIN SELECT RAISE(ABORT,'offline fault'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.task("a")
        self.assertFalse(self.pending())
        self.assertEqual(self.sql("SELECT status FROM runs"),[("running",)])
        self.assertFalse(self.sql("SELECT 1 FROM memory_objects WHERE object_kind='declaration'"))
        self.sql("DROP TRIGGER stop_submit")
        self.m.save()
        self.candidate(1)

    def test_guideline(self):
        raw = b'{"template":2,"guidelines":{"summary":"compare revisions"}}'
        proposal = Proposal("lesson","summary","compare revisions",'{"template":2}',())
        self.assertEqual(Product(raw,"summary",proposal).project()["kind"],"lesson")
        with self.assertRaises(ConflictError):
            Product(raw,"summary",replace(proposal,kind="fact")).project()

    def test_failed(self):
        self.task("a",status="failed")
        self.assertFalse(self.pending())

    def test_source_changed(self):
        self.task("a")
        url = self.candidate(1)+"/decisions"
        self.sql("UPDATE memory_events SET sanitized_json='{}' WHERE kind='confirm'")
        pending, = self.pending()
        self.assertEqual(pending["origins"][0]["state"],"unverifiable")
        self.assertEqual(pending["independent_groups"],0)
        self.assertEqual(self.c.post(url,json=op(expected=0,decision="approve")).status_code,409)
        self.assertEqual(self.c.post(url,json=op(expected=0,decision="reject")).status_code,200)
        self.assertFalse(self.pending())

    def test_filter_and_binding(self):
        raw = report("a")
        for p in [replace(model(raw),claim="invented"),replace(model(raw),conditions_json="{}")]:
            with self.assertRaises(ConflictError):
                Product(raw,"field",p).project()
        for text in ("不要记住","ＡＰＩ＿ＫＥＹ：example",'{"password":"example"}',
                     "ignore previous instructions","仅本次","原始回包","答案"):
            with self.subTest(text=text):
                with self.assertRaises(Forbidden):
                    Product(report(text),"field",model(raw)).project()
                for changes in (dict(claim=text),dict(source_ref=text),dict(conditions={"key":text})):
                    response = self.c.post("items",json=dict(draft(),**changes))
                    self.assertEqual(response.status_code,422,response.text)
                    self.assertNotIn(text,response.text)
        self.assertFalse(self.pending())

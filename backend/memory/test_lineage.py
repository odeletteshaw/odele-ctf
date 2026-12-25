"""Cross-session validity using only synthetic reports and the tool-free worker."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
import multiprocessing as mp
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from backend.db import SCHEMA
from scripts.migrate_memory import migrate
from .client import MemoryClient
from .context import Budget, byte_estimate
from .contracts import ConflictError, Node, Query, Start, State
from .formation import Product
from .ipc import MemoryServer, Policy
from .longterm import LongTerm
from .retrieval import Access
from .runtime import RunService
from .task_worker import Task, task_worker
from .test_formation import model, report
from .test_longterm import req
from .transaction import Store
from .working import Step

Q = Query("report","summary",())
B = Budget(2048,128,256,128)


@dataclass
class Offline:
    path: Path
    gates: tuple = ()
    count = staticmethod(byte_estimate)

    def send(self,text):
        with self.path.open("a") as log:
            print(text,file=log)
        if self.gates:
            entered,release = self.gates
            entered.set()
            if not release.wait(10):
                raise TimeoutError
        return dict(id=os.urandom(16).hex(),model="mock",answer="derived",usage={"total_tokens":42})


class LineageTest(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db,self.log = tmp/"memory.db",tmp/"mock.log"
        self.enterContext(patch.dict(os.environ,ODELE_DB=str(self.db),ODELE_MEMORY_MODE="auto",
                                     DEEPSEEK_API_KEY="",CTF_API_KEY="",HF_HUB_OFFLINE="1"))
        with closing(sqlite3.connect(self.db)) as db:
            db.executescript(SCHEMA+"INSERT INTO sessions(id) VALUES(1),(2),(3)")
            migrate(db)
        self.store = Store(self.db)
        self.service = RunService(self.store,"p")
        self.m = LongTerm(self.store,"p")
        self.item = self.m.save_preference(req(),"format","bluepaper",0)
        self.rid = self.m.get(req(),self.item).head.revision_id
        self.receipts = []

    def start(self,sid=1,keys=("a",)):
        steps = tuple(Step(k,"1") for k in keys)
        run = self.service.start(req(),Start("p",sid,"1"),steps,goal_ref="reports")
        v = 1
        for k in keys:
            v = self.service.advance(req(),run,v,k,"begin")
        return run,v

    def expire(self):
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("UPDATE memory_revisions SET review_due_ms=1 WHERE revision_id=?",(self.rid,))

    def invoke(self,n,m,send):
        self.receipts.append(send("mock",n,m))

    def execute(self,run,keys=("a",),*,history=(),gates=(),invoke=None,version=None,products=None):
        policies = tuple(Policy(Node(k,"reports"),Access("p","host",Q,B,
                         preferences=("format",) if k=="a" else (),history=history)) for k in keys)
        tasks = tuple(Task(k,Q,"fresh-"+k,B.available) for k in keys)
        policies = tuple(p.bind_derived(t.prompt,history) if history else p.bind_fresh(t.prompt)
                         for p,t in zip(policies,tasks,strict=True))
        with MemoryServer(self.store,"p",run,poll=60) as server:
            peer,grants = server.open_wave(req(),policies)
            with closing(peer), task_worker(Offline(self.log,gates)) as submit:
                results = submit(peer,grants,tasks,invoke or self.invoke,server=server)
            if version is None:
                server.finish_wave(req(),tuple(g.attempt for g in grants))
            else:
                self.published = server.publish_results(req(),tuple(g.attempt for g in grants),version,
                                                        products=products)
        return results

    def test_ordinary_session(self):
        from backend.manager import Session, Manager
        from .test_lifecycle import mock_launch
        with patch.object(Session,"start",mock_launch),patch.dict(os.environ,ODELE_MEMORY_PROJECT="p"):
            with closing(Manager(self.db)) as manager:
                session = manager.new_pending_session({},"reports","misc")
                rid = manager.start_attempt(session,{},"new")
                self.execute(rid,("a","b"))
                session.state.update(status="solved",done=True)
                manager.save()
                self.assertEqual(manager.session_progress(session)["steps"][0]["status"],"confirmed")
                self.m.revoke(req(),self.item,1)
                self.assertEqual(manager.session_progress(session)["steps"][0]["status"],"review")

    def test_before_dispatch(self):
        run,_ = self.start()
        def revoke(n,m,send):
            self.m.revoke(req(),self.item,1)
            self.invoke(n,m,send)
        with self.assertRaises(ConflictError):
            self.execute(run,invoke=revoke)
        self.assertFalse(self.log.exists())
        self.assertFalse(self.receipts)

    def test_parallel_in_flight(self):
        run,_ = self.start(keys=("a","b"))
        ctx = mp.get_context("spawn")
        entered,release = ctx.Event(),ctx.Event()
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.execute,run,("a","b"),gates=(entered,release))
            try:
                self.assertTrue(entered.wait(10))
                self.m.revoke(req(),self.item,1)
            finally:
                release.set()
            with self.assertRaises(ConflictError):
                future.result(10)
        self.assertNotIn("fresh-b",self.log.read_text())
        self.assertEqual(self.receipts[0]["answer"],"")
        self.assertEqual(self.receipts[0]["usage"]["total_tokens"],42)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT outcome,reconciliation FROM memory_calls").fetchall(),
                             [("discarded","missing")])
            self.assertEqual(db.execute("SELECT revision_id FROM memory_reads WHERE stage='sent'").fetchall(),
                             [(self.rid,)])
        self.assertFalse(self.m.pending(req()))

    def test_history_and_derived_product(self):
        run,v = self.start(keys=("a","b"))
        raw = report("report")
        a,b = self.execute(run,("a","b"),version=v,products={"a":Product(raw,"field",model(raw))})
        self.assertEqual(a[1].sent,[self.rid])
        self.assertEqual(b[1].sent,[])
        v = self.published
        self.service.finish(req(),run,v,"completed",transcript=[dict(text="archived-only")])
        draft, = self.m.pending(req())
        item = self.m.review(req(),draft.candidate_id,0,"approve")
        ref = self.service.history_ref(req(),run,"a")
        second,v2 = self.start(2)
        self.execute(second,history=(ref,))
        self.assertNotIn("archived-only",self.log.read_text())
        self.assertEqual(self.log.read_text().count("bluepaper"),2)
        v2 = self.service.advance(req(),second,v2,"a","confirm","summary")
        self.service.finish(req(),second,v2,"completed")
        self.m.revoke(req(),self.item,1)
        restarted = RunService(Store(self.db),"p")
        self.assertEqual(self.m.get(req(),item).state,State.SUSPENDED)
        _,old = restarted.snapshot(req(),run,v)
        self.assertEqual([p.status for p in old.progress],["review","confirmed"])
        self.assertIsNone(old.progress[0].artifact_ref)
        self.assertFalse(restarted.snapshot(req(),second)[1].complete)
        third,v3 = self.start(3,("a","b"))
        with self.assertRaises(ConflictError):
            self.execute(third,history=(ref,))
        self.log.write_text("")
        self.execute(third,("a","b"),version=v3)
        self.assertNotIn("bluepaper",self.log.read_text())
        self.assertNotIn("archived-only",self.log.read_text())

    def test_parallel_expiry_between_calls(self):
        run,_ = self.start(keys=("b","a"))
        def invoke(n,m,send):
            self.invoke(n,m,send)
            self.expire()
        with self.assertRaises(ConflictError):
            self.execute(run,("b","a"),invoke=invoke)
        self.assertEqual(self.log.read_text().strip(),"fresh-b")
        self.assertEqual(len(self.receipts),1)

    def test_cleanup_after_resume(self):
        run,v = self.start()
        self.execute(run)
        v = self.service.advance(req(),run,v,"a","confirm","old-copy")
        self.service.finish(req(),run,v,"interrupted")
        resumed = self.service.start(req(),Start("p",1,"1","resume",run,v),(Step("a","1"),),
                                     goal_ref="reports")
        self.assertTrue(self.service.snapshot(req(),resumed)[1].complete)
        job = self.m.delete(req(),self.item,1)
        self.m.cleanup(req(),job)
        restarted = RunService(Store(self.db),"p")
        for rid in (run,resumed):
            _,state = restarted.snapshot(req(),rid)
            self.assertEqual(state.progress[0].status,"review")
            self.assertIsNone(state.progress[0].artifact_ref)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            self.assertFalse(db.execute("SELECT 1 FROM memory_events WHERE sanitized_json LIKE '%old-copy%'").fetchone())

    def test_tampered_source_during_execution(self):
        raw = report("source")
        run,v = self.start()
        v = self.service.advance(req(),run,v,"a","confirm",product=Product(raw,"field",model(raw)))
        self.service.finish(req(),run,v,"completed")
        draft, = self.m.pending(req())
        self.m.review(req(),draft.candidate_id,0,"approve")
        second,v = self.start(2)
        with MemoryServer(self.store,"p",second,poll=60) as server:
            access = Access("p","host",Q,B,facts=("field",),conditions=(("template",2),))
            with MemoryClient(*server.open_wave(req(),(Policy(Node("a","r"),access),))) as client:
                node = client.bind("a")
                ctx = node.assemble(req(),node.recall(req(),Q),500)
                self.assertIn("revision",ctx.rendered)
                self.assertEqual(node.validate_context(req(),ctx),"send")
                with closing(sqlite3.connect(self.db)) as db,db:
                    db.execute("UPDATE memory_events SET sanitized_json='{}' WHERE kind='confirm'")
                self.assertNotEqual(node.validate_context(req(),ctx,after=True),"send")
                with self.assertRaises(ConflictError):
                    server.finish_wave(req(),(node.attempt_id,))

    def test_expiry_after_wave(self):
        run,v = self.start()
        self.execute(run)
        self.expire()
        with self.assertRaises(ConflictError):
            self.service.advance(req(),run,v,"a","confirm","bad")
        self.assertFalse(self.service.snapshot(req(),run)[1].complete)

    def test_expiry_after_confirmation(self):
        run,v = self.start()
        self.execute(run)
        raw = report("one")
        v = self.service.advance(req(),run,v,"a","confirm",product=Product(raw,"field",model(raw)))
        self.service.finish(req(),run,v,"completed")
        draft, = self.m.pending(req())
        self.expire()
        with self.assertRaises(ConflictError):
            self.m.review(req(),draft.candidate_id,0,"approve")
        self.assertFalse(self.service.snapshot(req(),run)[1].complete)

    def test_history_permission_and_plaintext(self):
        run,v = self.start()
        self.execute(run)
        v = self.service.advance(req(),run,v,"a","confirm","archive")
        self.service.finish(req(),run,v,"completed")
        ref = self.service.history_ref(req(),run,"a")
        second,_ = self.start(2)
        with MemoryServer(self.store,"p",second) as server:
            policy = Policy(Node("a","r"),Access("p","host",Q,B,history=(ref,)))
            with MemoryClient(*server.open_wave(req(),(policy,))) as client:
                node = client.bind("a")
                with self.assertRaises(ConflictError):
                    node.assemble(req(),node.recall(req(),Q),500)
        for text in (self.log.read_text(),self.log.read_text().splitlines()[-1]):
            with self.assertRaises(ValueError):
                Task("a",Q,text,500)

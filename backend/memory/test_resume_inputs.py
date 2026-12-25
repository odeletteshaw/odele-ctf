"""Two audit regressions, on isolated stores and simulated report Workers."""
from contextlib import closing
import sqlite3
import unittest

from . import test_lineage as f
from .contracts import ConflictError, Node, Start
from .formation import Product
from .ipc import MemoryServer, Policy
from .retrieval import Access
from .runtime import RunService
from .task_worker import Task, task_worker
from .test_formation import model, report
from .test_longterm import req
from .transaction import Store
from .working import Step


class ResumeInputs(unittest.TestCase):
    setUp = f.LineageTest.setUp
    start = f.LineageTest.start
    invoke = f.LineageTest.invoke
    execute = f.LineageTest.execute

    def replay(self,keys):
        run,v = self.start(keys=keys)
        rows = self.execute(run,keys,version=v)
        v = self.published
        self.service.finish(req(),run,v,"completed")
        ref = self.service.history_ref(req(),run,"a")
        summary = rows[0][0]
        second,_ = self.start(2,keys)
        self.m.revoke(req(),self.item,1)
        before = self.log.read_bytes()
        with MemoryServer(self.store,"p",second) as server:
            access = Access("p","host",f.Q,f.B,history=(ref,))
            policy = Policy(Node("a","reader"),access).bind_derived("rewritten summary",(ref,))
            with self.assertRaises(ConflictError):
                server.open_wave(req(),(policy,))
        for actual,declared in ((summary,summary),("new\n"+summary.upper(), "new\n"+summary.upper()),
                                ("rewritten summary","new"),("untracked",None)):
            with MemoryServer(self.store,"p",second) as server:
                policies,tasks = [],[]
                for key in keys:
                    p = Policy(Node(key,"reader"),Access("p","host",f.Q,f.B))
                    text = actual if key==keys[-1] else "clean"
                    source = declared if key==keys[-1] else "clean"
                    policies.append(p.bind_fresh(source) if source else p)
                    tasks.append(Task(key,f.Q,text,f.B.available))
                peer,grants = server.open_wave(req(),tuple(policies))
                with self.assertRaises(ConflictError),closing(peer),task_worker(f.Offline(self.log)) as submit:
                    submit(peer,grants,tuple(tasks),self.invoke,server=server)
        self.assertEqual(before,self.log.read_bytes())
        self.execute(second,keys,version=self.service.snapshot(req(),second)[0])
        self.assertNotIn("bluepaper",self.log.read_bytes()[len(before):].decode())

    def test_single_replay(self):
        self.replay(("a",))

    def test_team_replay(self):
        self.replay(("a","b"))

    def interrupt(self,keys):
        self.steps = tuple(Step(k,"1") for k in (*keys,"final"))
        s = self.service
        run = s.start(req(),Start("p",1,"1"),self.steps,goal_ref="reports")
        v = 1
        for key in keys:
            v = s.advance(req(),run,v,key,"begin")
        raw = report("private-unselected")
        products = {key:Product(raw,"field",model(raw)) for key in keys}
        self.execute(run,keys,version=v,products=products)
        v = self.published
        s.finish(req(),run,v,"interrupted")
        self.assertFalse(self.m.pending(req()))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertFalse(db.execute("SELECT 1 FROM memory_events WHERE sanitized_json LIKE '%private-unselected%'").fetchall())
        return run,v

    def resume(self,parent,v,mode="resume"):
        self.service = RunService(Store(self.db),"p")
        return self.service.start(req(),Start("p",1,"1",mode,parent,v if mode=="resume" else None),
                                  self.steps,goal_ref="reports")

    def transfer(self,keys):
        child = self.resume(*self.interrupt(keys))
        self.service.finish(req(),child,1,"interrupted")
        last = self.resume(child,1)
        s = self.service
        self.assertEqual(s.snapshot(req(),last)[1].ready,("final",))
        v = s.advance(req(),last,1,"final","begin")
        v = s.advance(req(),last,v,"final","confirm","done")
        close = req()
        for _ in range(2):
            s.finish(close,last,v,"completed")
        candidate, = self.m.pending(req())
        self.assertEqual(len(candidate.proposal.source_refs),1)
        item = self.m.review(req(),candidate.candidate_id,0,"approve")
        self.assertEqual(self.m.get(req(),item).head.body,"revision")
        again = self.resume(last,v)
        self.service.finish(req(),again,1,"completed")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memory_candidates").fetchone()[0],1)
            self.assertFalse(db.execute("SELECT 1 FROM memory_events WHERE json_type(sanitized_json,'$.product') IS NOT NULL").fetchall())
        self.m.revoke(req(),self.item,1)
        self.assertFalse(s.snapshot(req(),last)[1].complete)
        self.assertIsNone(self.m.get(req(),item).head)

    def test_single_resume(self):
        self.transfer(("a",))

    def test_team_resume(self):
        self.transfer(("a","b"))

    def test_modified_material(self):
        run,v = self.interrupt(("a",))
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("""UPDATE memory_events SET sanitized_json=json_set(sanitized_json,
                       '$.product.claim','changed') WHERE kind='confirm'""")
        child = self.resume(run,v)
        self.assertEqual(self.service.snapshot(req(),child)[1].progress[0].status,"review")
        self.assertFalse(self.m.pending(req()))

    def test_retry(self):
        child = self.resume(*self.interrupt(("a",)),mode="retry")
        self.assertEqual(self.service.snapshot(req(),child)[1].ready,("a","final"))
        with closing(sqlite3.connect(self.db)) as db:
            self.assertFalse(db.execute("SELECT 1 FROM memory_events WHERE json_type(sanitized_json,'$.product') IS NOT NULL").fetchall())

    def test_revoke_before_resume(self):
        run,v = self.interrupt(("a",))
        self.m.revoke(req(),self.item,1)
        child = self.resume(run,v)
        self.assertEqual(self.service.snapshot(req(),child)[1].progress[0].status,"review")
        self.assertFalse(self.m.pending(req()))

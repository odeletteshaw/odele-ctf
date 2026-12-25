"""Offline report batches. The crash tests terminate only disposable host processes."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
import multiprocessing as mp
import os
import sqlite3
import threading
import unittest
from unittest.mock import patch

from . import calls, test_lineage as fixture
from .contracts import ConflictError, Node, Start
from .formation import Product
from .client import MemoryClient
from .ipc import MemoryServer, Policy
from .retrieval import Access, Retrieval
from .runtime import RunService
from .task_worker import Task, task_worker
from .test_calls import Meter
from .test_formation import model, report
from .test_longterm import req
from .transaction import Store
from .working import Step


KEYS = ("b","a")
STEPS = tuple(Step(k,"1") for k in KEYS)


@contextmanager
def ready(path,log,run):
    policies = tuple(Policy(Node(k,"report"),Access("p","host",fixture.Q,fixture.B,
        preferences=("format",))).bind_fresh("report-"+k) for k in KEYS)
    tasks = tuple(Task(k,fixture.Q,"report-"+k,500) for k in KEYS)
    with MemoryServer(Store(path),"p",run) as server:
        peer,grants = server.open_wave(req(),policies)
        with closing(peer),task_worker(Meter(log)) as submit:
            submit(peer,grants,tasks,lambda n,m,send:send("mock",n,m),server=server)
        yield server,tuple(g.attempt for g in grants)


def products():
    raw = report("shared")
    return {k:Product(raw,"field",model(raw)) for k in KEYS}


def crash(path,log,run,version,pipe,after):
    with ready(path,log,run) as (server,ids):
        pipe.send(server.wave_id)
        original = calls.bind_result
        def cut(*args):
            original(*args)
            if not after:
                os._exit(41)
        with patch.object(calls,"bind_result",cut):
            server.publish_results(req("publish"),ids,version,products=products())
            os._exit(42)


class BatchTest(unittest.TestCase):
    setUp = fixture.LineageTest.setUp
    start = fixture.LineageTest.start

    def invisible(self,run,v):
        reader = RunService(Store(self.db),"p")
        current,state = reader.snapshot(req(),run)
        self.assertEqual(current,v)
        self.assertEqual([p.status for p in state.progress],["started","started"])
        for k in KEYS:
            with self.assertRaises(ConflictError):
                reader.history_ref(req(),run,k)
        self.assertFalse(self.m.pending(req()))
        with closing(sqlite3.connect(self.db)) as db:
            for query in ("SELECT 1 FROM memory_events WHERE kind='confirm'",
                          "SELECT 1 FROM memory_calls WHERE confirmation_id IS NOT NULL",
                          "SELECT 1 FROM node_attempts WHERE status='completed'",
                          "SELECT 1 FROM operation_receipts WHERE operation_id='publish'"):
                self.assertFalse(db.execute(query).fetchall())

    def test_reader_during_rollback_then_retry(self):
        run,v = self.start(keys=KEYS)
        other,_ = self.start(2)
        with closing(sqlite3.connect(self.db)) as db,db:
            db.execute("INSERT INTO node_attempts VALUES('observer',?,'observe','reader','reports','[]','running')",(other,))
        def observer(oid):
            return Retrieval(Store(self.db),req(),Access("p","observer",fixture.Q,fixture.B,
                preferences=("format",),history=(oid,)))
        refs = []
        entered,release = threading.Event(),threading.Event()
        original = calls.bind_result
        def fail(*args):
            original(*args)
            refs.append(args[0].execute("SELECT object_id FROM memory_events WHERE run_id=? AND event_id=?",
                                        (run,args[2])).fetchone()[0])
            entered.set()
            release.wait(10)
            raise RuntimeError("injected after first binding")
        with ready(self.db,self.log,run) as (server,ids):
            def publish():
                return server.publish_results(req("publish"),ids,v,products=products())
            with ThreadPoolExecutor(1) as pool,patch.object(calls,"bind_result",fail):
                future = pool.submit(publish)
                try:
                    self.assertTrue(entered.wait(10))
                    self.invisible(run,v)
                    with self.assertRaises(ConflictError):
                        observer(refs[0])
                finally:
                    release.set()
                with self.assertRaisesRegex(RuntimeError,"injected"):
                    future.result(10)
            self.invisible(run,v)
            self.assertEqual(publish(),v+1)
        self.assertEqual(self.service.published_version(req(),run,server.wave_id),v+1)
        oid = self.service.history_ref(req(),run,"a")
        with self.assertRaises(ConflictError):
            observer(oid)
        self.service.finish(req(),run,v+1,"completed")
        view = observer(oid)
        self.assertIn("bluepaper",view.assemble(req(),view.recall(req(),fixture.Q),500).rendered)
        self.assertEqual(len(self.m.pending(req())),1)

    def test_proposals_publish_with_own_node_only(self):
        run,v = self.start(keys=KEYS)
        policies = tuple(Policy(Node(k,"reader"),Access("p","host",fixture.Q,fixture.B),
                                (("check",("count",)),),True) for k in KEYS)
        events,items = [],products()
        with MemoryServer(self.store,"p",run) as server:
            peer,grants = server.open_wave(req(),policies)
            ids = tuple(g.attempt for g in grants)
            with MemoryClient(peer,grants) as client:
                for g in grants:
                    node = client.bind(g.node)
                    source = node.observe(req(),"check",'{"count":1}',())
                    proposal = node.propose(req(),replace(items[g.node].proposed,source_refs=(source,)))
                    items[g.node] = replace(items[g.node],event_id=proposal)
                    events.extend((source,proposal))
                    ctx = node.assemble(req(),node.recall(req(),fixture.Q),500)
                    dispatch = req()
                    plan = dict(candidates=[],base=7,prompt=7)
                    self.assertEqual(node.validate_context(dispatch,ctx,dispatch=plan),"send")
                    response = dict(model="mock",id=g.node,usage=dict(prompt_tokens=7,completion_tokens=2,total_tokens=9))
                    calls.acknowledge(server,g,dispatch.request_id,response,"returned",2)
            with self.assertRaises(ConflictError):
                server.publish_results(req(),ids,v,products={"a":items["b"]},event_ids=events)
            self.invisible(run,v)
            with closing(sqlite3.connect(self.db)) as db:
                self.assertFalse(db.execute("SELECT 1 FROM memory_events WHERE wave_id=? AND publish_seq IS NOT NULL",
                                            (server.wave_id,)).fetchall())
            version = server.publish_results(req(),ids,v,products=items,event_ids=events[::-1])
        self.assertEqual(version,v+1)
        self.service.finish(req(),run,version,"completed")
        draft, = self.m.pending(req())
        item = self.m.review(req(),draft.candidate_id,0,"approve")
        self.assertEqual(self.m.get(req(),item).head.body,"revision")

    def test_reverse_duplicate_and_conflict(self):
        run,v = self.start(keys=KEYS)
        with ready(self.db,self.log,run) as (server,ids):
            for partial in (ids[:1],ids+ids[:1],()):
                with self.assertRaises(ConflictError):
                    server.publish_results(req(),partial,v)
            with self.assertRaises(ConflictError):
                server.finish_wave(req(),ids)
            with self.assertRaises(ConflictError):
                server.publish_results(req(),ids,v-1)
            self.invisible(run,v)
            def publish(order):
                return server.publish_results(req("publish"),order,v,products=products())
            with ThreadPoolExecutor(2) as pool:
                self.assertEqual(list(pool.map(publish,(ids,ids[::-1]))),[v+1,v+1])
            with self.assertRaises(ConflictError):
                server.publish_results(req("publish"),ids,v)
            with self.assertRaises(ConflictError):
                server.publish_results(req(),ids,v,products=products())
        self.assertEqual(publish(ids),v+1)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("""SELECT json_extract(sanitized_json,'$.key') FROM memory_events
                WHERE kind='confirm' ORDER BY publish_seq""").fetchall(),[("a",),("b",)])
            self.assertEqual(db.execute("SELECT count(DISTINCT confirmation_id) FROM memory_calls").fetchone()[0],2)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            db.execute("UPDATE checkpoints SET state_json='broken' WHERE version=?",(v+1,))
            db.commit()
        self.assertTrue(self.service.snapshot(req(),run)[1].complete)

    def restart(self,after):
        run,v = self.start(keys=KEYS)
        ctx = mp.get_context("spawn")
        rx,tx = ctx.Pipe(False)
        proc = ctx.Process(target=crash,args=(self.db,self.log,run,v,tx,after))
        proc.start()
        tx.close()
        try:
            self.assertTrue(rx.poll(15))
            wave = rx.recv()
            proc.join(15)
            self.assertEqual(proc.exitcode,42 if after else 41)
        finally:
            rx.close()
            if proc.is_alive():
                proc.kill()
            proc.join()
            proc.close()
        service = RunService(Store(self.db),"p")
        self.assertEqual(service.published_version(req(),run,wave),v+1 if after else None)
        if not after:
            self.invisible(run,v)
        service.recover_orphans(req(),(run,))
        child = service.start(req(),Start("p",1,"1","resume",run,v+int(after)),STEPS,goal_ref="reports")
        version,state = service.snapshot(req(),child)
        if after:
            self.assertTrue(state.complete)
        else:
            self.assertEqual([p.status for p in state.progress],["review","review"])
            for key in KEYS:
                version = service.advance(req(),child,version,key,"reset_reviewed")
                version = service.advance(req(),child,version,key,"begin")
            with ready(self.db,self.log,child) as (server,ids):
                version = server.publish_results(req(),ids,version,products=products())
        service.finish(req(),child,version,"completed")
        self.assertEqual(len(self.log.read_text().splitlines()),2 if after else 4)
        self.assertEqual(len(self.m.pending(req())),1)

    def test_crash_mid_commit(self):
        self.restart(False)

    def test_crash_after_commit_before_ack(self):
        self.restart(True)

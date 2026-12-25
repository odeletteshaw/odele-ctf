import multiprocessing as mp
import os
from unittest.mock import patch
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from backend.db import SCHEMA
from scripts.migrate_memory import migrate
from .client import MemoryClient
from .context import Budget
from .contracts import ConflictError, Feedback, Node, Proposal, Query, Request, Start, Write
from .database import now_ms
from .ipc import MemoryServer, Policy
from .longterm import LongTerm
from .retrieval import Access
from .runtime import RunService
from .transaction import Store
from .working import Step

QUERY = Query("review","check",())


def write(op=None):
    return Write(uuid4().hex, now_ms()+5000, op or uuid4().hex)


def read():
    return Request("same-request-id", now_ms()+5000)


def exercise(sock, grants, pipe):
    with MemoryClient(sock, grants) as client:
        def call(key):
            node = client.bind(key)
            recalled = node.recall(read(), QUERY)
            ctx = node.assemble(read(), recalled, 600)
            return (key, recalled.entries[0].body, node.validate_context(read(),ctx))
        with ThreadPoolExecutor(6) as pool:
            pipe.send(list(pool.map(call, ["a","b"]*6)))
        pipe.send(client.bind("a").wait_invalidated(5))


class IPCTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"m.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA+"INSERT INTO sessions(id) VALUES(1);")
            migrate(db)
        self.store = Store(self.path)
        self.service = RunService(self.store,"p")
        self.run = self.service.start(write(),Start("p",1,"v"),(Step("check","v"),),goal_ref="g")
        self.long = LongTerm(self.store,"p")
        self.items = {k:self.long.save_preference(write(),k,k.upper(),0) for k in ("a","b")}
        self.policies = tuple(Policy(Node(k,"reader"),Access("p","host",QUERY,Budget(1000,10,10,0),
            preferences=(k,)),(("check",("count",)),),k=="a") for k in ("a","b"))

    def channel(self, **kwargs):
        self.server = MemoryServer(self.store,"p",self.run,poll=0.02,**kwargs)
        self.addCleanup(self.server.close)
        peer, grants = self.server.open_wave(write(),self.policies)
        self.addCleanup(peer.close)
        return peer, grants

    def client(self, **kwargs):
        c = MemoryClient(*self.channel(), **kwargs)
        self.addCleanup(c.close)
        return c

    def rows(self, sql):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql).fetchall()

    def test_spawn_shared_client_and_notification(self):
        peer, grants = self.channel()
        ctx = mp.get_context("spawn")
        rx,tx = ctx.Pipe(False)
        p = ctx.Process(target=exercise,args=(peer,grants,tx))
        p.start()
        peer.close()
        tx.close()
        try:
            self.assertTrue(rx.poll(10))
            self.assertEqual(rx.recv(),[(k,k.upper(),"send") for k in ["a","b"]*6])
            self.long.revoke(write(),self.items["a"],1)
            self.assertTrue(rx.poll(10))
            self.assertTrue(rx.recv())
            p.join(5)
            self.assertEqual(p.exitcode,0)
        finally:
            if p.is_alive():
                p.kill()
            p.join()
            p.close()
            rx.close()

    def test_forced_reordering_same_id(self):
        c = self.client()
        first = threading.Event()
        release = threading.Event()
        handle = self.server._handle
        def delay(msg):
            if msg["attempt"] == c.bind("a").attempt_id:
                first.set()
                release.wait(2)
            return handle(msg)
        self.server._handle = delay
        with ThreadPoolExecutor(2) as pool:
            a = pool.submit(c.bind("a").recall,read(),QUERY)
            self.assertTrue(first.wait(1))
            b = pool.submit(c.bind("b").recall,read(),QUERY)
            self.assertEqual(b.result(1).entries[0].body,"B")
            self.assertFalse(a.done())
            release.set()
            self.assertEqual(a.result(1).entries[0].body,"A")

    def test_lost_receipt_retry_and_late_response(self):
        c = self.client(timeout_ms=150,retries=2)
        a = c.bind("a")
        handle = self.server._handle
        calls, release = [], threading.Event()
        def delay(msg):
            result = handle(msg)
            calls.append((msg["request"],msg["operation"],result))
            if len(calls)==1:
                release.wait(2)
            return result
        self.server._handle = delay
        try:
            event = a.observe(write("repeat"),"check",'{"count":1}',())
            self.assertEqual(len(calls),2)
            self.assertNotEqual(calls[0][0],calls[1][0])
            self.assertEqual(calls[0][1:],calls[1][1:])
        finally:
            release.set()
        self.assertEqual(self.rows("SELECT event_id FROM memory_events WHERE kind='observe'"),[(event,)])
        self.assertEqual(a.recall(read(),QUERY).entries[0].body,"A")
        with self.assertRaises(ConflictError):
            a.observe(write("repeat"),"check",'{"count":2}',())
        self.assertFalse(c._pending)

    def test_forged_capability_and_scope(self):
        peer, grants = self.channel()
        bad = replace(grants[0],token=grants[1].token)
        with MemoryClient(peer,(bad,grants[1])) as c:
            with self.assertRaises(PermissionError):
                c.bind("a").recall(read(),QUERY)
            self.assertEqual(c.bind("b").recall(read(),QUERY).entries[0].body,"B")

    def test_recovery_preserves_progress_without_recall_or_proposals(self):
        with patch.dict(os.environ, ODELE_MEMORY_MODE="recovery"):
            node = self.client().bind("a")
            self.assertFalse(node.recall(read(),QUERY).entries)
            eid = node.observe(write(),"check",'{"count":3}',())
            with self.assertRaises(PermissionError):
                node.propose(write(),Proposal("fact","report","checked","{}",(eid,)))

    def test_node_writes_not_shared(self):
        c = self.client()
        a,b = c.bind("a"),c.bind("b")
        eid = a.observe(write(),"check",'{"count":3}',())
        proposal = Proposal("fact","report","checked","{}",(eid,))
        a.propose(write(),proposal)
        with self.assertRaises(PermissionError):
            b.propose(write(),proposal)
        with self.assertRaises(PermissionError):
            b.observe(write(),"check",'{"count":4}',(eid,))
        with self.assertRaises(PermissionError):
            b.observe(write(),"check",'{"other":"x"}',())
        with self.assertRaises(PermissionError):
            b.assemble(read(),a.recall(read(),QUERY),500)
        a.feedback(write(),Feedback("run",self.run,"missing",eid))
        self.assertEqual(self.rows("SELECT actor FROM memory_feedback"),[(a.attempt_id,)])
        self.assertEqual(self.rows("SELECT attempt_id,publish_seq FROM memory_events WHERE attempt_id IS NOT NULL"),
                         [(a.attempt_id,None)]*2)
        self.assertFalse(self.long.pending(read()))

    def test_invalidation_after_recall(self):
        c = self.client()
        a = c.bind("a")
        old = a.assemble(read(),a.recall(read(),QUERY),600)
        self.long.revoke(write(),self.items["a"],1)
        self.assertNotEqual(a.validate_context(read(),old),"send")
        self.assertTrue(a.wait_invalidated(2))
        with self.assertRaises(ConflictError):
            a.recall(read(),QUERY)
        with self.assertRaises(ConflictError):
            a.observe(write(),"check",'{"count":1}',())

    def test_sealed_attempt_cannot_write(self):
        c = self.client()
        a = c.bind("a")
        with self.assertRaises(ConflictError):
            self.server.finish_wave(write(),(a.attempt_id,))
        self.server.finish_wave(write(),(a.attempt_id,c.bind("b").attempt_id))
        self.assertTrue(a.wait_invalidated(2))
        with self.assertRaises(ConflictError):
            a.observe(write(),"check",'{"count":1}',())
        self.assertEqual(self.rows("SELECT status FROM node_attempts ORDER BY node_id"),
                         [("completed",),("completed",)])

    def test_timeout_and_disconnect(self):
        c = self.client(retries=0)
        a = c.bind("a")
        with self.assertRaises(TimeoutError):
            a.recall(Request("expired",0),QUERY)
        self.server.close()
        self.assertTrue(a.wait_invalidated(1))
        with self.assertRaises(ConnectionError):
            a.recall(read(),QUERY)

    def test_revocation_between_read_and_reply_without_watcher(self):
        self.server = MemoryServer(self.store,"p",self.run,poll=60)
        self.addCleanup(self.server.close)
        c = MemoryClient(*self.server.open_wave(write(),self.policies))
        self.addCleanup(c.close)
        original = self.server._handle
        def withdraw(msg):
            answer = original(msg)
            self.long.revoke(write(),self.items["a"],1)
            return answer
        self.server._handle = withdraw
        with self.assertRaises(ConflictError):
            c.bind("a").recall(read(), QUERY)

    def test_backpressure_disconnect_while_pending(self):
        from .wire import BusyError
        c = MemoryClient(*self.channel(workers=1,limit=1),retries=0)
        self.addCleanup(c.close)
        started,release = threading.Event(),threading.Event()
        old = self.server._handle
        def slow(msg):
            started.set()
            release.wait(3)
            return old(msg)
        self.server._handle = slow
        with ThreadPoolExecutor(1) as pool:
            f = pool.submit(c.bind("a").recall,read(),QUERY)
            try:
                self.assertTrue(started.wait(2))
                with self.assertRaises(BusyError):
                    c.bind("b").recall(read(),QUERY)
                c.close()
                with self.assertRaises(ConnectionError):
                    f.result(1)
            finally:
                release.set()
        self.assertFalse(c._pending)

    def test_request_feedback_scoped_to_attempt(self):
        c = self.client()
        a,b = c.bind("a"),c.bind("b")
        ctx = a.assemble(read(),a.recall(read(), QUERY),500)
        self.assertEqual(a.validate_context(read(),ctx),"send")
        signal = Feedback("request",read().request_id,"helpful")
        a.feedback(write(),signal)
        with self.assertRaises(PermissionError):
            b.feedback(write(),signal)
        self.assertEqual(self.rows("SELECT stage FROM memory_reads"),[("validated",)])

    def test_new_wave_new_grants_after_revoke(self):
        c = self.client()
        a = c.bind("a")
        self.long.revoke(write(),self.items["a"],1)
        self.assertTrue(a.wait_invalidated(2))
        self.server.finish_wave(write(),())
        old = self.server
        fresh = self.client()
        self.assertNotEqual(fresh.bind("a").attempt_id,a.attempt_id)
        self.assertEqual(fresh.bind("a").recall(read(),QUERY).status,"empty")
        self.assertEqual(fresh.bind("b").recall(read(),QUERY).entries[0].body,"B")
        old.close()
        self.assertEqual(fresh.bind("b").recall(read(),QUERY).entries[0].body,"B")

    def test_published_proposal_requires_host_product(self):
        from .formation import Product
        v = self.service.advance(write(),self.run,1,"check","begin")
        c = self.client()
        a = c.bind("a")
        with self.assertRaises(ValueError):
            a.observe(write(),"check",'{"count":"不要记住"}',())
        ev = a.observe(write(),"check",'{"count":1}',())
        claim = Proposal("fact","field","revision",'{"template":2}',())
        eid = a.propose(write(),replace(claim,source_refs=(ev,)))
        product = Product(b'{"template":2,"fields":{"field":"revision"}}',"field",claim,eid)
        with self.assertRaises(ConflictError):
            self.service.advance(write(),self.run,v,"check","confirm",product=product)
        v = self.server.commit_wave(write(),(a.attempt_id,c.bind("b").attempt_id),(ev,eid),v)
        self.assertFalse(self.long.pending(read()))
        v = self.service.advance(write(),self.run,v,"check","confirm",product=product)
        self.service.finish(write(),self.run,v,"completed")
        candidate, = self.long.pending(read())
        item = self.long.review(write(),candidate.candidate_id,0,"approve")
        self.assertEqual(self.long.get(read(),item).head.body,"revision")

    def test_atomic_wave_and_dependencies(self):
        c = self.client()
        a,b = c.bind("a"),c.bind("b")
        other = b.observe(write(),"check",'{"count":4}',())
        ev = a.observe(write(),"check",'{"count":1}',())
        proposal = a.propose(write(),Proposal("fact","key","value","{}",(ev,)))
        with self.assertRaises(ConflictError):
            self.server.commit_wave(write(),(a.attempt_id,), (ev,other),1)
        with self.assertRaises(ConflictError):
            self.server.commit_wave(write(),(a.attempt_id,b.attempt_id), (proposal,),1)
        with self.assertRaises(ConflictError):
            self.server.commit_wave(write(),(a.attempt_id,b.attempt_id), (ev,proposal),9)
        self.assertEqual(self.service.snapshot(read(),self.run)[0],1)
        with self.assertRaises(ConflictError):
            self.server.commit_wave(write(),(a.attempt_id,),(proposal,ev),1)
        for attempts in ((a.attempt_id,b.attempt_id),(b.attempt_id,a.attempt_id)):
            self.assertEqual(self.server.commit_wave(write("commit"),attempts,(proposal,ev),1),2)
        self.assertEqual(self.rows("""SELECT kind,publish_seq FROM memory_events
            WHERE attempt_id IS NOT NULL ORDER BY publish_seq"""),
            [("observe",None),("observe",2),("propose",3)])
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE checkpoints SET state_json='bad' WHERE version=2")
            db.commit()
        self.assertEqual(self.service.snapshot(read(),self.run)[0],2)
        with MemoryServer(self.store,"p",self.run) as new:
            policy = replace(self.policies[0],node=Node("next","reviewer",("a",)))
            with MemoryClient(*new.open_wave(write(),(policy,))) as client:
                self.assertEqual(client.bind("next").recall(read(),QUERY).entries[0].body,"A")

    def test_expiration_notice_without_epoch_change(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE memory_revisions SET review_due_ms=? WHERE item_id=?",
                       (now_ms()+300,self.items["a"]))
            db.commit()
        client = self.client()
        self.assertTrue(client.bind("a").wait_invalidated(2))
        self.assertFalse(client.bind("b").wait_invalidated(0))

    def test_joint_context_revocation_before_dispatch(self):
        items = []
        query = Query("handover","check",(),("review","routing"))
        for key in ("limit","queue"):
            proposal = Proposal("lesson",key,"review routing "+key,"{}",())
            cid = self.long.propose_verified(write(),proposal,key,"source-"+key)
            items.append(self.long.review(write(),cid,0,"approve"))
        self.policies = tuple(replace(p,access=replace(p.access,strategy="p1-text-v4",
            query=query,preferences=(),lessons=("limit","queue"))) for p in self.policies)
        node = self.client().bind("a")
        ctx = node.assemble(read(),node.recall(read(),query),600)
        self.assertEqual(len(ctx.revision_ids),2)
        self.assertEqual(node.validate_context(read(),ctx),"send")
        self.long.revoke(write(),items[0],1)
        self.assertNotEqual(node.validate_context(read(),ctx),"send")

    def test_compact_context_ipc_roundtrip(self):
        proposal = Proposal("lesson","review","Check totals.","{}",())
        cid = self.long.propose_verified(write(),proposal,"group","source")
        item = self.long.review(write(),cid,0,"approve")
        self.policies = tuple(replace(p,access=replace(p.access,strategy="p1-text-v3",
                                                      lessons=("review",))) for p in self.policies)
        a = self.client().bind("a")
        ctx = a.assemble(read(),a.recall(read(),QUERY),600)
        ref, = ctx.citations
        self.assertEqual(ref.revision_id,self.long.get(read(),item).head.revision_id)
        self.assertEqual(a.validate_context(read(),ctx),"send")
        self.assertEqual(a.validate_context(read(),replace(ctx,citations=())),"rebuild")

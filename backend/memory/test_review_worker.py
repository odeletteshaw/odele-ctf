from contextlib import closing
import multiprocessing as mp
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from backend.db import SCHEMA
from backend.manager import Manager
from scripts.migrate_memory import migrate
from .contracts import ConflictError
from .longterm import LongTerm
from .review_worker import read,write
from .runtime import RunService
from .transaction import Store


class FakeTransport:
    def __init__(self,log,fail=None,gate=None):
        self.log,self.fail,self.gate = log,fail,gate

    def prepare(self,key):
        if self.gate:
            entered,proceed = self.gate
            entered.set()
            if not proceed.wait(10):
                raise TimeoutError

        def send(prompt):
            with self.log.open("a") as out:
                print(os.getpid(),key,"bluepaper" in prompt,"greentea" in prompt,file=out)
            if self.fail=="crash":
                os._exit(23)
            return key!=self.fail
        return send


class ReverseTransport(FakeTransport):
    def prepare(self,key):
        def send(prompt):
            if key=="a" and not self.gate.wait(10):
                raise TimeoutError
            return True
        return send


class ReviewWorkerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"review.db"
        self.log = Path(tmp.name)/"mock.log"
        env = patch.dict(os.environ,ODELE_DB=str(self.path),ODELE_MEMORY_MODE="auto",
                         ODELE_MEMORY_PROJECT="demo",DEEPSEEK_API_KEY="")
        env.start()
        self.addCleanup(env.stop)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA)
            migrate(db)
        self.manager = Manager(self.path)
        self.addCleanup(lambda:self.manager.close())
        self.s = self.manager.new_preference_review("review")
        store = Store(self.path)
        self.service = RunService(store,"demo")
        self.owner = LongTerm(store,"demo")
        self.a = self.owner.save_preference(write(),"a","bluepaper",0)
        self.b = self.owner.save_preference(write(),"b","greentea",0)

    def review(self,keys,fail=None,gate=None,**opts):
        return self.manager.review_preferences(self.s,keys,FakeTransport(self.log,fail,gate),**opts)

    def restart(self):
        self.manager.close()
        self.manager = Manager(self.path)
        self.s = self.manager.sessions[0]

    def test_reverse_completion(self):
        from . import review_worker
        release = mp.get_context("spawn").Event()
        order = []
        ack = review_worker.acknowledge
        def capture(server,grant,*args):
            result = ack(server,grant,*args)
            order.append(grant.node)
            if grant.node=="b":
                release.set()
            return result
        with patch.object(review_worker,"acknowledge",capture):
            run = self.manager.review_preferences(self.s,("a","b"),ReverseTransport(self.log,gate=release))
        self.assertEqual(order,["b","a"])
        rows = self.manager._db.execute("""SELECT json_extract(sanitized_json,'$.key') FROM memory_events
            WHERE run_id=? AND kind='confirm' ORDER BY publish_seq""",(run,))
        self.assertEqual([x[0] for x in rows],["a","b"])
        self.assertTrue(self.service.snapshot(read(),run)[1].complete)

    def test_host_entry_isolation(self):
        from backend.worker import worker_main
        with self.assertRaises(ConflictError):
            self.s.start()
        with self.assertRaises(ValueError):
            worker_main({"kind":"custom"},None,None,preference_review=())
        LongTerm(Store(self.path),"other").save_preference(write(),"foreign","private",0)
        with self.assertRaises(ConflictError):
            self.review(("foreign",))
        with patch.dict(os.environ,ODELE_MEMORY_MODE="recovery"):
            with self.assertRaises(ConflictError):
                self.review(("a",))
        self.assertFalse(self.log.exists())
        self.assertFalse(self.service.history(read(),self.s.id))

    def test_single_crash_and_resume(self):
        with self.assertRaises(ConflictError):
            self.review(("a",),"crash")
        self.assertEqual(self.service.history(read(),self.s.id)[0].status,"interrupted")
        self.restart()
        with self.assertRaises(ConflictError):
            self.review(("a",),action="resume")
        run = self.review(("a",),action="resume",reset=("a",))
        self.assertTrue(self.service.snapshot(read(),run)[1].complete)
        self.assertEqual(len(self.log.read_text().splitlines()),2)
        db = self.manager._db
        self.assertEqual([tuple(x) for x in db.execute("""SELECT outcome,reconciliation,
            confirmation_id IS NOT NULL FROM memory_calls ORDER BY rowid""")],
            [("pending","unknown",0),("returned","missing",1)])
        self.assertEqual(db.execute("SELECT count(*) FROM memory_reads WHERE stage='sent'").fetchone()[0],1)

    def test_team_retry_and_cleanup(self):
        with self.assertRaises(ConflictError):
            self.review(("a","b"),"b")
        self.restart()
        prior = self.service.history(read(),self.s.id)[0]
        self.assertEqual([p.status for p in self.service.snapshot(read(),prior.run_id)[1].progress],
                         ["started","started"])
        with self.assertRaises(ConflictError):
            self.review(("a","b"),action="resume",reset=("b",))
        self.review(("a","b"),action="resume",reset=("a","b"))
        retry = self.review(("a","b"),action="retry")
        rows = [line.split() for line in self.log.read_text().splitlines()]
        self.assertEqual(sorted(x[1] for x in rows),["a","a","a","b","b","b"])
        for pid,key,a,b in rows:
            self.assertNotEqual(int(pid),os.getpid())
            self.assertEqual((a,b),("True","False") if key=="a" else ("False","True"))
        db = self.manager._db
        self.assertEqual(db.execute("SELECT count(*) FROM memory_reads WHERE stage='validated'").fetchone()[0],6)
        db.executescript("""CREATE TRIGGER inject BEFORE DELETE ON sessions
                            BEGIN SELECT RAISE(ABORT,'failure'); END;""")
        with self.assertRaises(ConflictError):
            self.manager.delete(self.s)
        self.assertIn(self.s,self.manager.sessions)
        self.assertTrue(self.service.snapshot(read(),retry)[1].complete)
        db.executescript("DROP TRIGGER inject;")
        self.manager.delete(self.s)
        self.manager.save()
        for name in ("sessions","runs","memory_calls","memory_reads","node_attempts","memory_events","checkpoints",
                     "memory_feedback","run_transcripts"):
            self.assertEqual(db.execute(f"SELECT count(*) FROM {name}").fetchone()[0],0,name)
        self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
        self.assertEqual(self.owner.get(read(),self.a).head.body,"bluepaper")

    def test_correction_invalidates_confirmation_and_folder_isolation(self):
        self.manager.new_folder("reviews")
        self.s.folder = "reviews"
        other = self.manager.new_preference_review("other")
        first = self.review(("a",))
        self.owner.save_preference(write(),"a","revised",1)
        self.assertFalse(self.service.snapshot(read(),first)[1].complete)
        with self.assertRaises(ConflictError):
            self.review(("a",),action="resume")
        self.review(("a",),action="resume",reset=("a",))
        self.manager.delete_folder("reviews")
        self.assertEqual(self.manager.sessions,[other])
        self.assertEqual(self.service.history(read(),self.s.id),())
        self.assertEqual(self.owner.get(read(),self.a).head.body,"revised")

    def test_orphan_requires_exact_host_confirmation(self):
        # Simulate host loss after the worker died but before the terminal write.
        with patch.object(RunService,"recover_orphans",return_value=0):
            with self.assertRaises(ConflictError):
                self.review(("a",),"crash")
        run = self.service.history(read(),self.s.id)[0]
        self.assertEqual(run.status,"running")
        self.restart()
        with self.assertRaises(ConflictError):
            self.manager.delete(self.s)
        for orphan in (None,"unrelated"):
            with self.assertRaises(ConflictError):
                self.review(("a",),action="resume",reset=("a",),confirmed_orphan=orphan)
        self.assertEqual(len(self.log.read_text().splitlines()),1)
        self.review(("a",),action="resume",reset=("a",),confirmed_orphan=run.run_id)
        self.assertEqual([r.status for r in self.service.history(read(),self.s.id)],
                         ["interrupted","completed"])

    def test_operator_stop_is_not_replayed(self):
        ctx = mp.get_context("spawn")
        entered,proceed = ctx.Event(),ctx.Event()
        def stop():
            if entered.wait(10):
                self.s.stop()
        thread = threading.Thread(target=stop)
        thread.start()
        try:
            with self.assertRaises(ConflictError):
                self.review(("a",),gate=(entered,proceed))
        finally:
            thread.join()
        self.assertTrue(entered.is_set())
        self.assertFalse(self.log.exists())
        self.assertEqual(self.service.history(read(),self.s.id)[0].status,"interrupted")
        self.manager.delete(self.s)

    def test_revoke_between_assembly_and_send(self):
        ctx = mp.get_context("spawn")
        entered,proceed = ctx.Event(),ctx.Event()
        def revoke():
            if entered.wait(10):
                self.owner.revoke(write(),self.a,1)
                proceed.set()
        thread = threading.Thread(target=revoke)
        thread.start()
        try:
            with self.assertRaises(ConflictError):
                self.review(("a",),gate=(entered,proceed))
        finally:
            thread.join()
        self.assertTrue(proceed.is_set())
        self.assertFalse(self.log.exists())

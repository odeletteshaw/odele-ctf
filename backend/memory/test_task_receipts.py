"""Offline ordinary-session launch and finalization at real SQLite commit boundaries."""
from concurrent.futures import ThreadPoolExecutor
import multiprocessing as mp
import os
import sqlite3
import threading
import unittest
from unittest.mock import patch

from backend.controller import Controller
from backend.manager import Manager
from . import test_session_tasks as fixture
from .contracts import ConflictError
from .lifecycle import write
from .repositories.runs import Runs
from .runtime import RunService
from .transaction import Store


def crash_host(path,team,after):
    # Only disposable test processes terminate here. The simulated Worker has already exited.
    case = fixture.SessionTasksTest()
    case.root = path.parent
    manager = Manager(path)
    close = Runs.close
    finish = RunService.finish

    def cut_before(run,status):
        close(run,status)
        os._exit(41)

    def cut_after(*args,**kwargs):
        finish(*args,**kwargs)
        os._exit(42)

    cut = patch.object(RunService,"finish",cut_after) if after else patch.object(Runs,"close",cut_before)
    with cut,patch.object(Controller,"_cleanup_stale_envs"):
        Controller(manager).run_memory_task(case.plan(team),request_id="launch")


class TaskReceiptsTest(unittest.TestCase):
    setUp = fixture.SessionTasksTest.setUp
    plan = fixture.SessionTasksTest.plan
    ledger = fixture.SessionTasksTest.ledger
    restart = fixture.SessionTasksTest.restart

    def submit(self,plan,request_id="launch",**kwargs):
        return Controller(self.manager).run_memory_task(plan,request_id=request_id,**kwargs)

    def check(self,s,status,nodes,*,runs=1,candidates=1):
        db = self.manager._db
        self.assertTrue(s.state["done"])
        self.assertEqual(s.state["status"],status)
        if status=="completed":
            self.assertEqual(s.state["replies"],db.execute("""SELECT count(*) FROM memory_calls
                WHERE run_id=? AND confirmation_id IS NOT NULL""",(s.state["session_run"],)).fetchone()[0])
        row = db.execute("""SELECT s.status,json_extract(s.state,'$.status'),r.status,r.run_id
            FROM sessions s JOIN runs r ON r.run_id=json_extract(s.state,'$.session_run')
            AND r.session_id=s.id WHERE s.id=?""",(s.id,)).fetchone()
        self.assertEqual(row,(status,status,status,s.state["session_run"]))
        self.assertEqual(db.execute("SELECT count(*) FROM sessions").fetchone()[0],1)
        self.assertEqual(db.execute("SELECT count(*) FROM runs").fetchone()[0],runs)
        self.assertEqual(db.execute("SELECT count(*) FROM memory_candidates").fetchone()[0],candidates)
        self.assertEqual(len(self.owner.pending(write())),candidates)
        self.assertEqual(db.execute("SELECT count(*) FROM memory_calls").fetchone()[0],nodes)
        self.assertEqual(sum(len(self.ledger(rid)) for rid, in db.execute("SELECT run_id FROM runs")
                             if (self.root/rid).exists()),nodes)
        self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def crash(self,team,after):
        self.manager.close()
        proc = mp.get_context("spawn").Process(target=crash_host,args=(self.path,team,after))
        proc.start()
        try:
            proc.join(30)
            self.assertEqual(proc.exitcode,42 if after else 41)
        finally:
            if proc.is_alive():
                proc.kill()
                proc.join()
            proc.close()
        self.manager = Manager(self.path)
        plan = self.plan(team)
        s = self.submit(plan)
        n = len(plan.jobs)
        self.check(s,"completed" if after else "interrupted",n,candidates=int(after))
        if not after:
            p = self.manager.session_progress(s)
            args = dict(session_id=s.id,action="resume",expected=(p["run_id"],p["version"]))
            resumed = self.submit(plan,"resume",**args)
            self.assertEqual(resumed.task_answers,{})
            self.restart()
            self.check(self.submit(plan,"resume",**args),"completed",n,runs=2)
            with self.assertRaises(ConflictError):
                self.submit(plan)

    def test_single_before_commit(self):
        self.crash(False,False)

    def test_team_before_commit(self):
        self.crash(True,False)

    def test_single_after_commit(self):
        self.crash(False,True)

    def test_team_after_commit(self):
        self.crash(True,True)

    def test_lost_close_reply(self):
        original = RunService.finish
        def lost(*args,**kwargs):
            original(*args,**kwargs)
            raise TimeoutError("committed")
        with patch.object(RunService,"finish",lost):
            s = self.submit(self.plan(True))
        self.assertEqual(len(s.task_answers),2)
        self.check(s,"completed",2)
        # Recreate a legacy cancelled projection, including both persisted fields.
        with self.manager._db as db:
            db.execute("""UPDATE sessions SET status='cancelled',
                state=json_set(state,'$.status','cancelled','$.done',1)""")
        self.check(self.restart(),"completed",2)
        self.check(self.submit(self.plan(True)),"completed",2)

    def test_candidate_failure_and_resume(self):
        db = self.manager._db
        with db:
            db.execute("""CREATE TRIGGER fail_close AFTER INSERT ON memory_candidates
                BEGIN SELECT RAISE(ABORT,'injected'); END""")
        plan = self.plan()
        with self.assertRaisesRegex(sqlite3.IntegrityError,"injected"):
            self.submit(plan)
        with db:
            db.execute("DROP TRIGGER fail_close")
        s = self.submit(plan)
        self.check(s,"interrupted",1,candidates=0)
        p = self.manager.session_progress(s)
        resumed = self.submit(plan,"resume",session_id=s.id,action="resume",expected=(p["run_id"],p["version"]))
        self.check(resumed,"completed",1,runs=2)

    def test_concurrent_and_changed_launch(self):
        arrived,release = threading.Event(),threading.Event()
        def wait(key,n):
            arrived.set()
            return release.wait(15)
        plan = self.plan(True,before=wait)
        with ThreadPoolExecutor(2) as pool:
            future = pool.submit(self.submit,plan)
            try:
                self.assertTrue(arrived.wait(15))
                existing = pool.submit(self.submit,plan).result(timeout=5)
                self.assertTrue(existing.is_running())
                with self.assertRaises(ConflictError):
                    self.submit(self.plan(False))
                with self.assertRaises(ConflictError):
                    self.submit(plan,title="changed")
            finally:
                release.set()
            self.assertIs(future.result(timeout=15),existing)
        self.check(existing,"completed",2)

    def test_lost_start_reply_and_retry(self):
        original = Store.write
        def lost(store,scope,req,action,*args,**kwargs):
            receipt = original(store,scope,req,action,*args,**kwargs)
            if action=="session.transition":
                raise TimeoutError("committed launch")
            return receipt
        with patch.object(Store,"write",lost):
            s = self.submit(self.plan())
        self.check(s,"completed",1)
        p = self.manager.session_progress(s)
        opts = dict(session_id=s.id,action="retry",expected=(p["run_id"],p["version"]))
        self.submit(self.plan(),"retry",**opts)
        self.restart()
        # A new retry is an independent source run. Replaying that retry must not add a third draft.
        self.check(self.submit(self.plan(),"retry",**opts),"completed",2,runs=2,candidates=2)
        self.assertEqual(self.manager._db.execute(
            "SELECT count(DISTINCT run_id) FROM memory_candidates").fetchone()[0],2)

    def test_rolled_back_launch_and_deleted_replay(self):
        db = self.manager._db
        with db:
            db.execute("""CREATE TRIGGER fail_launch AFTER INSERT ON runs
                BEGIN SELECT RAISE(ABORT,'injected'); END""")
        with self.assertRaises(ConflictError):
            self.submit(self.plan())
        self.assertFalse(self.manager.sessions)
        self.assertFalse(db.execute("SELECT id FROM sessions").fetchall())
        with db:
            db.execute("DROP TRIGGER fail_launch")
        s = self.submit(self.plan())
        self.check(s,"completed",1)
        self.manager.delete(s)
        with self.assertRaises(ConflictError):
            self.submit(self.plan())
        self.assertFalse(db.execute("SELECT id FROM sessions").fetchall())

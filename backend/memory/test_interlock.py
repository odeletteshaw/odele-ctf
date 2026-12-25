"""AF-4: offline crash, recovery, billing and exclusive ownership of synthetic report hosts."""
from contextlib import closing
from dataclasses import replace
import multiprocessing as mp
import sqlite3
import unittest
from unittest.mock import patch

from backend.controller import Controller
from backend.manager import Manager, Session
from scripts.memory_release import snapshot
from scripts.migrate_memory import recover, resume_p1
from . import billing, test_billing, test_multibatch, test_session_tasks
from .contracts import ConflictError
from .lifecycle import write
from .transaction import Store


def competing_host(path):
    try:
        with closing(Manager(path)):
            pass
    except ValueError as exc:
        if "another host" in str(exc):
            return
        raise
    raise AssertionError("second owner accepted")


class InterlockTest(unittest.TestCase):
    setUp = test_session_tasks.SessionTasksTest.setUp
    submit = test_session_tasks.SessionTasksTest.submit

    def child(self,fn,code,*args):
        with closing(mp.get_context("spawn").Process(target=fn,args=args)) as p:
            p.start()
            p.join(45)
            if p.is_alive():
                p.kill()
                p.join()
            self.assertEqual(p.exitcode,code)

    def test_exclusive(self):
        alias = self.root/"alias.db"
        alias.symlink_to(self.path)
        self.child(competing_host,0,alias)
        for action in (lambda:Manager(self.path),lambda:snapshot(alias),
                       lambda:recover(alias,None,self.root/"copy",incident=True)):
            with self.assertRaisesRegex(ValueError,"another host"):
                action()
        self.manager.close()
        with closing(Manager(alias)):
            self.child(competing_host,0,self.path)

    def exercise(self,width):
        self.manager.close()
        self.child(test_multibatch.crash,44,self.path,width)
        frozen,ready = self.root/"frozen",self.root/"ready"
        self.assertEqual(recover(self.path,None,frozen,incident=True),"recovery")
        with self.assertRaisesRegex(ValueError,"interrupted runs"):
            resume_p1(frozen,ready)
        self.assertFalse(ready.exists())
        plan = test_multibatch.reports(self.root,width)
        with closing(Manager(frozen)) as host:
            ctl = Controller(host)
            session, = host.sessions
            cp = host.session_progress(session)
            self.assertEqual(cp["status"],"interrupted")
            self.assertEqual([s["status"] for s in cp["steps"]],
                             ["confirmed"]*8+["review"]*width+["pending"]*(4-width))
            parent = cp["run_id"]
            lines = test_billing.records(self.root/parent)
            self.assertEqual(len(lines),9)
            args = dict(session_id=session.id,action="resume",expected=(parent,cp["version"]),
                        reset=tuple(j.key for j in plan.jobs[8:8+width]))
            with patch.object(Session,"start") as start:
                for attempt in (lambda:host.new_session({},"report","ordinary"),
                        lambda:host.new_pending_session({},"draft","ordinary"),
                        lambda:host.start_pending_session(session,{}),
                        lambda:ctl.retry_session(session.id),
                        lambda:ctl.guidance_session(session.id,"go"),
                        lambda:ctl.run_memory_task(plan),
                        lambda:ctl.run_memory_task(plan,**args)):
                    with self.assertRaises(ConflictError):
                        attempt()
                start.assert_not_called()
            self.assertEqual(cp,host.session_progress(session))
            self.assertEqual(len(host.sessions),1)
            self.assertEqual(len(test_billing.records(self.root/parent)),9)
        store = Store(frozen)
        for reason in ("unsettled","unpriced"):
            with self.assertRaisesRegex(ValueError,reason):
                resume_p1(frozen,ready)
            self.assertFalse(ready.exists())
            bill = replace(lines[-1],nano_usd=None) if reason=="unsettled" else lines[-1]
            billing.reconcile(store,"demo",write(),[bill])
        report = resume_p1(frozen,ready)
        self.assertEqual(snapshot(ready)["billing"],report["billing"])
        self.assertEqual(report["billing"]["calls"],9)
        with closing(Manager(ready)) as host:
            session, = host.sessions
            self.assertEqual(cp,host.session_progress(session))
            Controller(host).run_memory_task(plan,**args)
            done = host.session_progress(session)
            self.assertEqual(done["status"],"completed")
            self.assertEqual(len(test_billing.records(self.root/done["run_id"])),4)
            self.assertEqual([s["status"] for s in done["steps"]],["confirmed"]*12)
            self.assertEqual(host._db.execute("SELECT count(*) FROM memory_candidates").fetchone()[0],1)
            self.assertFalse(host._db.execute("PRAGMA foreign_key_check").fetchall())
        self.assertEqual(snapshot(ready)["billing"]["calls"],13)
        with closing(Manager(ready)) as host:
            self.assertEqual(host.session_progress(host.sessions[0]),done)

    def test_single(self):
        self.exercise(1)

    def test_team(self):
        self.exercise(4)

    def test_last_check(self):
        # Change the journal after the host check, just as a worker requests permission.
        from .ipc import MemoryServer
        prior = MemoryServer._record_validation
        def cut(server,*args):
            with closing(sqlite3.connect(self.path)) as db,db:
                db.execute("UPDATE migration_snapshot SET state='recovery'")
            return prior(server,*args)
        with patch.object(MemoryServer,"_record_validation",cut),self.assertRaises((ConflictError,EOFError,ConnectionError)):
            self.submit(test_billing.priced(self.root,True))
        self.assertFalse((self.root/self.manager.active.state["session_run"]).exists())
        self.assertEqual(self.manager.active.state["status"],"interrupted")
        with self.assertRaises(ConflictError):
            self.manager.new_pending_session({},"test","ordinary")

    def test_billing_in_deleted_session(self):
        s = self.submit(test_billing.priced(self.root))
        self.manager.delete(s)
        self.manager.close()
        self.assertEqual(snapshot(self.path)["billing"]["calls"],1)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE memory_billing SET reconciliation='duplicate'")
        with self.assertRaisesRegex(ValueError,"conflicting"):
            snapshot(self.path)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute("UPDATE memory_billing SET reconciliation='matched',statement_digest=NULL,nano_usd=NULL")
        with self.assertRaisesRegex(ValueError,"unsettled"):
            snapshot(self.path)

    def test_stop_while_ordinary_task_active(self):
        from .test_lifecycle import mock_launch
        with patch.object(Session,"start",mock_launch):
            s = self.manager.new_session({},"local","ordinary")
            with self.manager._db as db:
                db.execute("UPDATE migration_snapshot SET state='recovery'")
            controller = Controller(self.manager)
            controller.step()
            self.assertFalse(s.is_running())
            self.assertNotEqual(self.manager.session_progress(s)["status"],"running")
            with self.assertRaises(ConflictError):
                controller.retry_session(s.id)

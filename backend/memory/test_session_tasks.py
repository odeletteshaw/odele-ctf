"""Ordinary session entry, real spawned worker, offline transport and separate mock statement."""
from contextlib import closing
from dataclasses import dataclass, replace
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.controller import Controller
from backend.db import SCHEMA
from backend.manager import Manager
from scripts.migrate_memory import migrate
from . import calls
from .api import memory_router
from .context import Budget, byte_estimate
from .contracts import ConflictError, Query
from .inputs import capture_user
from .lifecycle import write
from .longterm import LongTerm
from .retrieval import Access
from .runtime import RunService
from .session_tasks import SPEC, Job, Plan
from .test_api import op
from .transaction import Store


@dataclass
class Reports:
    ledger: Path
    fault: str
    count = staticmethod(byte_estimate)

    def send(self,text):
        if self.fault=="exit" and "second" in text:
            os._exit(31)
        answer = "weekly" if "weekly" in text else "empty"
        key = uuid4().hex
        n,m = self.count(text),self.count(answer)
        with self.ledger.open("a") as out:
            print(json.dumps([hashlib.sha256(key.encode()).hexdigest(),n,m,"bluepaper" in text]),file=out)
        result = dict(id=key,answer=answer,model="mock")
        if self.fault!="missing":
            result["usage"] = dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m)
        if self.fault=="no-id":
            del result["id"]
        return result


class SessionTasksTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root/"task.db"
        self.enterContext(patch.dict(os.environ,ODELE_DB=str(self.path),ODELE_MEMORY_MODE="auto",
                                     ODELE_MEMORY_PROJECT="demo",DEEPSEEK_API_KEY="",CTF_API_KEY=""))
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA)
            migrate(db)
        self.enterContext(patch.object(Controller,"_cleanup_stale_envs"))
        self.manager = Manager(self.path)
        self.addCleanup(lambda:self.manager.close())
        self.owner = LongTerm(Store(self.path),"demo")
        self.pref = self.owner.save_preference(write(),"format","bluepaper",0)
        self.service = RunService(Store(self.path),"demo")

    def ledger(self,run):
        return [json.loads(x) for x in (self.root/run).read_text().splitlines()]

    def plan(self,team=False,fault="",before=None):
        access = Access("demo","host",Query("report","summary",()),Budget(2048,256,256,128),
                        preferences=("format",))
        question = capture_user("demo","first","query","Extract frequency")
        report = capture_user("demo","first","report",'{"template":2,"fields":{"frequency":"weekly"}}')
        jobs = (Job("first",(question,),access,report,"frequency"),)
        if team:
            jobs += (Job("second",(capture_user("demo","second","query","second summary"),),replace(access,preferences=())),)
        def statement(run):
            rows = [row[:3] for row in self.ledger(run)]
            if fault=="extra":
                rows.append(rows[0])
            if fault=="cost":
                rows[0][1] += 1
            return rows[::-1]
        return Plan(jobs,"mock",lambda run:Reports(self.root/run,fault),statement,before)

    def submit(self,plan):
        return Controller(self.manager).run_memory_task(plan,title="report")

    def restart(self):
        self.manager.close()
        self.manager = Manager(self.path)
        return self.manager.sessions[-1]

    def common(self,team):
        s = self.submit(self.plan(team))
        progress = self.manager.session_progress(s)
        run = progress["run_id"]
        self.assertEqual(progress["status"],"completed")
        self.assertEqual(s.task_answers,{"first":"weekly",**({"second":"empty"} if team else {})})
        self.assertEqual([x[3] for x in self.ledger(run)],[True,False] if team else [True])
        app = FastAPI()
        app.include_router(memory_router(self.manager))
        client = self.enterContext(TestClient(app,base_url="http://testserver/api/memory/"))
        def feedback():
            return client.get("feedback").json()
        report = feedback()
        rows = {c["node_id"]:c for c in report["calls"]}
        self.assertEqual(set(rows),set(s.task_answers))
        self.assertEqual(len({c["wave_id"] for c in rows.values()}),1)
        for c in rows.values():
            self.assertEqual((c["session_id"],c["run_id"],c["result_status"]),(s.id,run,"confirmed"))
            self.assertEqual(c["selected"],[v["revision_id"] for v in c["sent"]])
        self.assertEqual(report["call_totals"]["total_tokens"],sum(n+m for _,n,m,_ in self.ledger(run)))
        self.assertEqual(report["call_totals"]["statement_tokens"],report["call_totals"]["total_tokens"])
        self.assertEqual(len({c["statement_digest"] for c in rows.values()}),1)
        first = rows["first"]
        for target,key,kind in (("run",run,"verified"),("request",first["request_id"],"helpful"),
                                ("read",first["sent"][0]["read_id"],"helpful")):
            self.assertEqual(client.post("feedback",json=op(run_id=run,target_kind=target,
                                                          target_id=key,kind=kind)).status_code,200)
        self.assertEqual(feedback()["coverage"]["sent"]["rated"],1)
        for c in feedback()["calls"]:
            self.assertEqual(c["run_rating"],"verified")
            self.assertEqual(c["rating"],"helpful" if c["node_id"]=="first" else None)
        draft, = self.owner.pending(write())
        self.owner.review(write(),draft.candidate_id,0,"approve")
        job = self.plan().jobs[0]
        access = replace(job.access,preferences=(),facts=("frequency",),conditions=(("template",2),))
        next_job = Job("followup",(capture_user("demo","followup","query","Summarize cadence"),),access)
        other = self.submit(replace(self.plan(),jobs=(next_job,)))
        self.assertEqual(other.task_answers,{"followup":"weekly"})
        self.assertNotIn("weekly",str(s.state)+str(s.spec))
        self.manager.delete(other)
        self.assertEqual(len(feedback()["calls"]),len(rows))

    def test_single(self):
        self.common(False)

    def test_team(self):
        self.common(True)

    def test_revocation_before_dispatch(self):
        def revoke(key,n):
            self.owner.revoke(write(),self.pref,1)
        with self.assertRaises(ConflictError):
            self.submit(self.plan(True,before=revoke))
        s = self.manager.active
        self.assertFalse((self.root/s.state["session_run"]).exists())
        self.assertEqual(self.manager.session_progress(s)["status"],"interrupted")
        self.assertFalse(self.owner.pending(write()))

    def test_origin_revocation_and_authorization(self):
        first = self.submit(self.plan())
        ref = self.service.history_ref(write(),first.state["session_run"],"first")
        plan = self.plan()
        job = Job("followup",(self.manager.task_output(first,"first"),),replace(plan.jobs[0].access,history=(ref,)))
        inherited = replace(plan,jobs=(job,))
        self.assertEqual(self.submit(inherited).state["status"],"completed")
        self.owner.revoke(write(),self.pref,1)
        with self.assertRaises(ConflictError):
            self.submit(inherited)
        self.assertFalse((self.root/self.manager.active.state["session_run"]).exists())
        with self.assertRaises(PermissionError):
            self.submit(replace(plan,jobs=(replace(job,access=replace(job.access,project="other")),)))

    def test_transaction_failure(self):
        original = calls.bind_result
        def stop(*args):
            original(*args)
            raise RuntimeError("first binding")
        with patch.object(calls,"bind_result",stop),self.assertRaisesRegex(RuntimeError,"first binding"):
            self.submit(self.plan(True))
        db = self.manager._db
        self.assertEqual(db.execute("SELECT count(*),count(confirmation_id) FROM memory_calls").fetchone(),(2,0))
        self.assertFalse(db.execute("SELECT 1 FROM memory_events WHERE kind='confirm'").fetchall())
        self.assertFalse(self.owner.pending(write()))
        self.assertEqual(self.manager.active.task_answers,{})

    def test_session_projection_after_commit(self):
        s = self.submit(self.plan())
        with self.manager._db as db:
            db.execute("""UPDATE sessions SET state=json_set(state,'$.status','running','$.done',0),
                status='running' WHERE id=?""",(s.id,))
        s = self.restart()
        self.assertEqual(s.state["status"],"completed")
        self.assertTrue(s.state["done"])
        self.assertEqual(len(self.owner.pending(write())),1)

    def test_restart_repairs_status_column_without_json_change(self):
        s = self.submit(self.plan())
        with self.manager._db as db:
            db.execute("UPDATE sessions SET status='running' WHERE id=?", (s.id,))
        restored = self.restart()
        row = self.manager._db.execute("SELECT status FROM sessions WHERE id=?", (s.id,)).fetchone()
        self.assertEqual(row[0], "completed")
        self.assertEqual(restored.state["status"], row[0])

    def test_usage_gate(self):
        for fault in ("missing","no-id","extra","cost"):
            with self.subTest(fault=fault),self.assertRaises(ConflictError):
                self.submit(self.plan(True,fault))
            s = self.manager.active
            self.assertEqual(self.manager.session_progress(s)["status"],"interrupted")
            self.assertFalse(self.manager._db.execute("SELECT 1 FROM memory_calls WHERE confirmation_id IS NOT NULL").fetchall())
            self.assertFalse(self.owner.pending(write()))
            with self.service.store.read("demo",write()) as r:
                totals = calls.report(r.items.db,"demo",0,10)["call_totals"]
            self.assertEqual(totals["statement_matched"],0)
            self.assertIsNone(totals["statement_tokens"])

    def test_worker_exit_and_resume(self):
        with self.assertRaises((EOFError,ConnectionError)):
            self.submit(self.plan(True,"exit"))
        s = self.restart()
        parent = s.state["session_run"]
        self.assertEqual([p["status"] for p in self.manager.session_progress(s)["steps"]],["review","review"])
        self.assertEqual(self.manager._db.execute("SELECT count(*) FROM memory_calls WHERE outcome='pending'").fetchone()[0],1)
        for reset in ((),("second",)):
            with self.assertRaises(ConflictError):
                self.manager.start_attempt(s,SPEC,"resume",plan=self.plan(True),reset=reset)
        progress = self.manager.session_progress(s)
        controller = Controller(self.manager)
        controller.run_memory_task(self.plan(True),session_id=s.id,action="resume",
                                   reset=("first","second"),expected=(parent,progress["version"]))
        run = s.state["session_run"]
        self.assertNotEqual(parent,run)
        self.assertEqual(len(self.ledger(run)),2)
        with self.service.store.read("demo",write()) as r:
            totals = calls.report(r.items.db,"demo",0,10)["call_totals"]
        self.assertEqual((totals["pending"],totals["statement_matched"],totals["statement_tokens"]),(1,2,None))
        self.assertEqual(len(self.owner.pending(write())),1)
        self.assertEqual(len(self.manager.session_progress(s,history=True)["archives"]),1)

    def test_commit_then_restart(self):
        with patch.object(RunService,"finish",side_effect=RuntimeError("after publication")):
            with self.assertRaises(RuntimeError):
                self.submit(self.plan())
        s = self.restart()
        self.assertFalse(self.owner.pending(write()))
        with self.assertRaises(ConflictError):
            self.manager.start_attempt(s,SPEC,"resume",plan=self.plan(True))
        run = self.manager.start_attempt(s,SPEC,"resume",plan=self.plan())
        self.assertFalse((self.root/run).exists())
        self.assertEqual(len(self.owner.pending(write())),1)
        retry = self.manager.start_attempt(s,SPEC,"retry",plan=self.plan())
        self.assertEqual(len(self.ledger(retry)),1)
        self.assertEqual(self.manager.session_progress(s)["mode"],"retry")

    def test_no_spec_dispatch(self):
        with self.assertRaises(ConflictError):
            self.manager.new_session(SPEC,"report","ordinary")
        s = self.manager.new_pending_session(SPEC,"report","ordinary")
        with self.assertRaises(ConflictError):
            s.start()
        with self.assertRaises(ConflictError):
            self.manager.start_pending_session(s,{"kind":"custom"})
        self.manager.start_pending_session(s,SPEC,plan=self.plan())
        with self.assertRaises(ConflictError):
            self.manager.start_attempt(s,SPEC,"retry")

"""AF-1. Only synthetic evidence, isolated SQLite and the local mock transport."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import json
import multiprocessing as mp
import os
from threading import Barrier, Event
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.controller import Controller
from backend.manager import Manager
from . import disputes, test_session_tasks
from .api import memory_router
from .contracts import ConflictError, Proposal, State, Start
from .working import Step
from .lifecycle import write
from .longterm import LongTerm
from .repositories.candidates import Candidates
from .test_api import op
from .test_multibatch import job, reports
from .transaction import Store


def conflicting(root,width,reverse):
    jobs = job("west"),job("east",value="monthly")
    return replace(reports(root,width),jobs=jobs[::-1] if reverse else jobs)


def host(path,width,reverse):
    with patch.object(Controller,"_cleanup_stale_envs"):
        manager = Manager(path)
        Controller(manager).run_memory_task(conflicting(path.parent,width,reverse))
        os._exit(42)


def crash_vote(path,cid,stamp,req,after):
    decide = Candidates.decide
    def cut(*args):
        decide(*args)
        if not after:
            os._exit(41)
    with patch.object(Candidates,"decide",cut):
        LongTerm(Store(path),"demo").review(req,cid,0,"approve",joint=stamp)
        os._exit(42)


class DisputeTest(unittest.TestCase):
    setUp = test_session_tasks.SessionTasksTest.setUp
    submit = test_session_tasks.SessionTasksTest.submit
    def restart(self):
        self.manager.close()
        self.manager = Manager(self.path)

    def spawn(self,fn,code,*args):
        self.manager.close()
        with closing(mp.get_context("spawn").Process(target=fn,args=(self.path,*args))) as p:
            p.start()
            p.join(35)
            if p.is_alive():
                p.kill()
                p.join()
            self.assertEqual(p.exitcode,code)
        self.manager = Manager(self.path)

    def read(self,value="empty"):
        plan = replace(reports(self.root,1),jobs=(job("cadence",value=None),))
        s = self.submit(plan)
        self.assertEqual(s.task_answers,{"cadence":value})
        sent = (self.root/s.state["session_run"]).with_suffix(".sent").read_text()
        if value=="empty":
            self.assertEqual(json.loads(sent),"cadence")
        else:
            self.assertIn(value,sent)
            self.assertNotIn("weekly" if value=="monthly" else "monthly",sent)
        return s

    def pending(self):
        return {c.proposal.claim:c.candidate_id for c in self.owner.pending(write())}

    def stamp(self,cid):
        return self.owner.dispute(write(),cid)["snapshot"]

    def exercise(self,width,reverse):
        self.spawn(host,42,width,reverse)
        ids = self.pending()
        self.assertEqual(set(ids),{"weekly","monthly"})
        db = self.manager._db
        self.assertEqual(db.execute("SELECT count(DISTINCT wave_id) FROM node_attempts").fetchone()[0],2//width)
        self.assertEqual(db.execute("SELECT count(*) FROM memory_items WHERE kind='fact'").fetchone()[0],0)
        stamp = self.stamp(ids["monthly"])
        for cid in ids.values():
            self.assertEqual(stamp,self.stamp(cid))
            for action in ("approve","reject"):
                with self.assertRaises(ConflictError):
                    self.owner.review(write(),cid,0,action)
        self.read()
        self.restart()
        winner = ids["monthly"]
        self.assertEqual(stamp,self.stamp(winner))
        item = self.owner.review(write(),winner,0,"approve",joint=stamp)
        self.assertFalse(self.pending())
        self.assertEqual(self.owner.get(write(),item).head.body,"monthly")
        self.assertEqual(self.manager._db.execute("""SELECT count(*),count(DISTINCT operation_id),
            count(target_id) FROM consolidation_decisions""").fetchone(),(2,1,1))
        self.read("monthly")

    def test_single_cross_wave(self):
        self.exercise(1,False)

    def test_single_cross_wave_reversed(self):
        self.exercise(1,True)

    def test_team_one_wave(self):
        self.exercise(2,False)

    def test_team_reversed(self):
        self.exercise(2,True)

    def test_concurrent_joint_votes(self):
        self.submit(conflicting(self.root,2,False))
        ids = self.pending()
        stamp = self.stamp(ids["weekly"])
        barrier = Barrier(2)
        def vote(value):
            barrier.wait(5)
            try:
                self.owner.review(write(),ids[value],0,"approve",joint=stamp)
                return value
            except ConflictError:
                return None
        with ThreadPoolExecutor(2) as pool:
            votes = list(pool.map(vote,ids))
        self.assertEqual(votes.count(None),1)
        self.read(next(v for v in votes if v))
        self.assertFalse(self.pending())

    def test_crash_before_and_after_vote(self):
        self.submit(conflicting(self.root,2,False))
        winner = self.pending()["weekly"]
        stamp = self.stamp(winner)
        req = write()
        self.spawn(crash_vote,41,winner,stamp,req,False)
        self.assertEqual(len(self.pending()),2)
        self.assertEqual(self.stamp(winner),stamp)
        self.read()
        self.spawn(crash_vote,42,winner,stamp,req,True)
        item = self.owner.review(req,winner,0,"approve",joint=stamp)
        self.assertEqual(self.owner.get(write(),item).head.body,"weekly")
        self.assertEqual(self.manager._db.execute("SELECT count(*) FROM consolidation_decisions").fetchone()[0],2)
        with self.assertRaises(ConflictError):
            self.owner.review(req,winner,0,"reject",joint=stamp)
        self.read("weekly")

    def draft(self,value,source,cond='{"template":2}',owner=None):
        p = Proposal("fact","frequency",value,cond,())
        return (owner or self.owner).propose_verified(write(),p,source,source)

    def test_later_run_freezes_old_and_history_until_explicit_recheck(self):
        a = self.draft("weekly","one")
        item = self.owner.review(write(),a,0,"approve")
        s = self.read("weekly")
        self.submit(replace(reports(self.root,1),jobs=(job("update",value="monthly"),)))
        b = self.pending()["monthly"]
        self.assertEqual(self.owner.get(write(),item).state,State.SUSPENDED)
        self.assertEqual(self.manager.session_progress(s)["steps"][0]["status"],"review")
        self.read()
        with self.assertRaises(ConflictError):
            self.owner.recheck(write(),item,2)
        with self.assertRaises(ConflictError):
            self.owner.review(write(),b,0,"correct",target=item,version=2)
        self.owner.review(write(),b,0,"reject",joint=self.stamp(b))
        self.read()
        self.owner.recheck(write(),item,2)
        self.read("weekly")

    def test_api_counter_and_stale_group(self):
        self.submit(conflicting(self.root,2,False))
        app = FastAPI()
        app.include_router(memory_router(self.manager))
        c = self.enterContext(TestClient(app,base_url="http://testserver/api/memory/"))
        def queue():
            return {x["proposal"]["claim"]:x for x in c.get("candidates").json()["candidates"]}
        old = queue()
        a,b = (old[v]["candidate_id"] for v in ("weekly","monthly"))
        stamp = old["weekly"]["dispute"]["snapshot"]
        self.assertEqual(set(old["monthly"]["dispute"]["members"]),{a,b})
        self.assertEqual(c.post(f"candidates/{a}/evidence",json=op(expected=0,stance="refute",
            input_group="new",source_ref="check",verified=True)).status_code,200)
        group = queue()["monthly"]["dispute"]
        self.assertEqual(group["refuted"],[a])
        self.assertNotEqual(group["snapshot"],stamp)
        def vote(cid,version,joint):
            return c.post(f"candidates/{cid}/decisions",json=op(decision="approve",expected=version,joint=joint))
        self.assertEqual(vote(b,0,stamp).status_code,409)
        self.assertEqual(vote(a,1,group["snapshot"]).status_code,409)
        self.assertEqual(vote(b,0,None).status_code,409)
        self.read()
        self.assertEqual(vote(b,0,group["snapshot"]).status_code,200)
        self.read("monthly")

    def test_refutation_covers_duplicate_and_persists_after_rejection(self):
        a = self.draft("weekly","first")
        item = self.owner.review(write(),a,0,"approve")
        b = self.draft("weekly","another")
        c = self.draft("weekly","third")
        self.owner.supplement(write(),b,0,"negative","counter",stance="refute")
        self.assertEqual(self.owner.get(write(),item).state,State.SUSPENDED)
        self.assertCountEqual(self.owner.dispute(write(),b)["refuted"],[b,c])
        with self.assertRaises(ConflictError):
            self.owner.review(write(),c,0,"approve",target=item,version=2,joint=self.stamp(c))
        self.owner.review(write(),c,0,"reject",joint=self.stamp(c))
        with self.assertRaises(ConflictError):
            self.owner.recheck(write(),item,2)
        self.read()

    def test_changed_set_withdrawn_winner_and_isolation(self):
        a = self.draft("weekly","a")
        self.draft("monthly","b")
        stamp = self.stamp(a)
        self.draft("x","c",'{"template":true}')
        self.draft("other","d",owner=LongTerm(Store(self.path),"foreign"))
        self.assertEqual(self.stamp(a),stamp)
        self.draft("third","e")
        with self.assertRaises(ConflictError):
            self.owner.review(write(),a,0,"approve",joint=stamp)
        stamp = self.stamp(a)
        source = next(c.proposal.source_refs[0] for c in self.owner.pending(write()) if c.candidate_id==a)
        self.owner.withdraw_source(write(),source)
        self.assertNotEqual(stamp,self.stamp(a))
        with self.assertRaises(ConflictError):
            self.owner.review(write(),a,0,"approve",joint=self.stamp(a))
        self.assertEqual(len(self.pending()),4)

    def test_previous_database_with_unprotected_head(self):
        a = self.draft("weekly","one")
        item = self.owner.review(write(),a,0,"approve")
        with patch.object(disputes,"protect"):
            self.draft("monthly","two")
        self.restart()
        self.assertEqual(self.owner.get(write(),item).state,State.SUSPENDED)
        self.read()

    def test_later_node_finishes_first(self):
        self.manager._db.execute("INSERT INTO sessions(id) VALUES(99)")
        self.manager._db.commit()
        tasks = job("first"),job("last",value="monthly")
        steps = tuple(Step(t.key,"v1") for t in tasks)
        run = self.service.start(write(),Start("demo",99,"v1"),steps,goal_ref="reports")
        version = self.service.begin_wave(write(),run,1,tuple(t.key for t in tasks))
        release = Event()
        def extract(task):
            if task.key=="first":
                self.assertTrue(release.wait(5))
            return task.product(json.loads(task.report.text)["fields"]["frequency"])
        with ThreadPoolExecutor(2) as pool:
            first,last = (pool.submit(extract,t) for t in tasks)
            try:
                version = self.service.advance(write(),run,version,"last","confirm",product=last.result())
                self.assertFalse(self.pending())
            finally:
                release.set()
            version = self.service.advance(write(),run,version,"first","confirm",product=first.result())
        self.service.finish(write(),run,version,"completed")
        ids = self.pending()
        self.assertEqual(set(ids),{"weekly","monthly"})
        self.assertEqual(self.stamp(ids["weekly"]),self.stamp(ids["monthly"]))
        self.read()

    def test_new_dispute_cancels_assembled_prompt(self):
        a = self.draft("weekly","a")
        self.owner.review(write(),a,0,"approve")
        plan = reports(self.root,1)
        def interrupt(key,n):
            self.draft("monthly","b")
        with self.assertRaises(ConflictError):
            self.submit(replace(plan,jobs=(job("cadence",value=None),),before_send=interrupt))
        self.assertFalse((self.root/self.manager.active.state["session_run"]).exists())
        self.read()

    def test_duplicate_stays_pending_for_separate_merge(self):
        a = self.draft("weekly","a")
        b = self.draft("weekly","b")
        self.draft("monthly","c")
        item = self.owner.review(write(),a,0,"approve",joint=self.stamp(a))
        other, = self.owner.pending(write())
        self.assertEqual(other.candidate_id,b)
        self.assertIsNone(self.owner.dispute(write(),b))
        self.owner.review(write(),b,0,"approve",target=item,version=1)
        self.assertEqual(len(self.owner.get(write(),item).head.source_refs),2)

    def test_session_deletion_cannot_release_other_side(self):
        plan = reports(self.root,1)
        s = self.submit(replace(plan,jobs=(job("one"),)))
        self.submit(replace(plan,jobs=(job("two",value="monthly"),)))
        with self.assertRaises(ConflictError):
            self.manager.delete(s)
        ids = self.pending()
        self.assertEqual(len(ids),2)
        a = ids["weekly"]
        self.owner.review(write(),a,0,"reject",joint=self.stamp(a))
        self.manager.delete(s)
        self.read()

    def test_new_counter_on_suspended_head_invalidates_joint_review(self):
        a = self.draft("weekly","one")
        item = self.owner.review(write(),a,0,"approve")
        b = self.draft("monthly","two")
        stamp = self.stamp(b)
        p = Proposal("fact","frequency","weekly",'{"template":2}',())
        source = self.owner.attest(write(),p,"g","verified","refute")
        self.owner.refute(write(),item,2,source)
        with self.assertRaises(ConflictError):
            self.owner.review(write(),b,0,"correct",joint=stamp,target=item,version=2)
        self.owner.review(write(),b,0,"correct",joint=self.stamp(b),target=item,version=2)
        self.read("monthly")

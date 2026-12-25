import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from backend.db import SCHEMA
from scripts.migrate_memory import migrate
from .contracts import ConflictError, Proposal, State, Write
from .database import now_ms
from .longterm import LongTerm
from .transaction import Store


def req(op=None):
    return Write(uuid4().hex, now_ms()+5000, op or uuid4().hex)


class LongTermTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "memory.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA)
            migrate(db)
        self.m = LongTerm(Store(self.path), "p")

    def rows(self, query):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(query).fetchall()

    def draft(self, key, claim, cond='{}', group=None):
        p = Proposal("fact", key, claim, cond, ())
        source = self.m.attest(req(), p, group or uuid4().hex, uuid4().hex)
        return replace(p, source_refs=(source,))

    def publish(self, key, claim, cond='{}', deps=()):
        cid = self.m.submit(req(), self.draft(key, claim, cond))
        return self.m.review(req(), cid, 0, "approve", dependencies=deps)

    def get(self, item):
        return self.m.get(req(), item)

    def test_proof_bound_to_claim_and_scope(self):
        p = self.draft("template", "v2")
        forged = replace(p, claim="v3")
        for candidate in [forged, replace(p, source_refs=()), replace(p, counter_refs=p.source_refs)]:
            cid = self.m.submit(req(), candidate)
            with self.assertRaises(ConflictError):
                self.m.review(req(), cid, 0, "approve")
            self.m.review(req(), cid, 0, "reject")
        with self.assertRaises(KeyError):
            LongTerm(self.m.store, "q").submit(req(), p)
        self.assertFalse(self.rows("SELECT 1 FROM memory_items"))
        self.assertEqual(self.m.pending(req()), ())

    def test_duplicate_source_groups_and_withdrawal(self):
        p = self.draft("x", "true", group="g")
        item = self.m.review(req(), self.m.submit(req(), p), 0, "approve")
        for i, group in enumerate(("g", "other"), start=1):
            cid = self.m.submit(req(), self.draft("x", "true", group=group))
            self.m.review(req(), cid, 0, "approve", target=item, version=i)
        rid = self.get(item).head.revision_id
        with self.m.store.read("p", req()) as r:
            self.assertEqual(r.evidence.counts(rid), {"support": 2})
        self.m.withdraw_source(req(), p.source_refs[0])
        self.assertEqual(self.get(item).state, State.SUSPENDED)
        self.m.recheck(req(), item, self.get(item).lock_version)
        self.assertEqual(self.get(item).state, State.ACTIVE)

    def test_withdraw_during_review(self):
        p = self.draft("x", "v1")
        cid = self.m.submit(req(), p)
        self.m.withdraw_source(req(), p.source_refs[0])
        with self.assertRaises(ConflictError):
            self.m.review(req(), cid, 0, "approve")
        self.assertEqual(len(self.m.pending(req())), 1)
        self.assertFalse(self.rows("SELECT 1 FROM memory_revisions"))

    def test_refutation_correction_and_chain(self):
        p = self.draft("x", "v1")
        item = self.m.review(req(), self.m.submit(req(), p), 0, "approve")
        old = self.get(item).head.revision_id
        child = self.publish("child", "c", deps=((old, "requires"),))
        leaf = self.publish("leaf", "l", deps=((self.get(child).head.revision_id, "derived_from"),))
        counter = self.m.attest(req(), p, "g2", "check2", "refute")
        self.m.refute(req(), item, 1, counter)
        for i in (item, child, leaf):
            self.assertEqual(self.get(i).state, State.SUSPENDED)
            self.assertIsNone(self.get(i).head)
            with self.assertRaises(ConflictError):
                self.m.recheck(req(), i, self.get(i).lock_version)
        cid = self.m.submit(req(), self.draft("x", "v2"))
        with self.assertRaises(ConflictError):
            self.m.review(req(), cid, 0, "correct", target=item, version=1, joint=self.m.dispute(req(),cid)["snapshot"])
        self.m.review(req(), cid, 0, "correct", target=item, version=2, joint=self.m.dispute(req(),cid)["snapshot"])
        self.assertEqual(self.get(item).head.body, "v2")
        self.assertEqual(self.get(child).state, State.SUSPENDED)
        self.assertEqual(self.rows("SELECT count(*) FROM memory_revisions WHERE supersedes_id IS NOT NULL"), [(1,)])

    def test_overlap_conflict_needs_manual_resolution(self):
        a = self.publish("x", "old", '{"v":2}')
        b = self.publish("x", "new", '{"v":2,"lang":"zh"}')
        c = self.publish("x", "third", '{"v":3}')
        self.assertEqual(self.get(c).state, State.ACTIVE)
        for item in (a,b):
            self.assertEqual(self.get(item).state, State.SUSPENDED)
            with self.assertRaises(ConflictError):
                self.m.recheck(req(), item, self.get(item).lock_version)
        self.m.revoke(req(), b, self.get(b).lock_version)
        self.assertEqual(self.get(a).state, State.SUSPENDED)
        self.m.recheck(req(), a, self.get(a).lock_version)
        self.assertEqual(self.get(a).state, State.ACTIVE)
        self.assertEqual(self.rows("SELECT state FROM memory_conflicts"), [("resolved",)])

    def test_concurrent_approval(self):
        cid = self.m.submit(req(), self.draft("key", "a"))
        def approve(_):
            try:
                return self.m.review(req(), cid, 0, "approve")
            except ConflictError:
                return None
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(approve, range(2))).count(None), 1)
        self.assertEqual(self.rows("SELECT count(*) FROM consolidation_decisions"), [(1,)])

    def test_delete_after_correction_and_revoke(self):
        item = self.publish("template", "old-private-value")
        copy = self.publish("copy", "copy-private-value", deps=((self.get(item).head.revision_id, "derived_from"),))
        cid = self.m.submit(req(), self.draft("template", "new-private-value"))
        self.m.review(req(), cid, 0, "correct", target=item, version=2, joint=self.m.dispute(req(),cid)["snapshot"])
        rid = self.get(item).head.revision_id
        dep = self.publish("dep", "stable", deps=((rid, "requires"),))
        other = self.publish("other", "unrelated")
        self.assertEqual(len(self.m.impact(req(), item)), 2)
        self.m.revoke(req(), item, 3)
        self.assertEqual(self.get(dep).state, State.SUSPENDED)
        job = self.m.delete(req("delete"), item, 4)
        self.m = LongTerm(Store(self.path), "p")
        self.assertEqual(self.m.job_status(req(), job), "pending")
        self.assertEqual(self.m.pending_deletions(req()), (job,))
        LongTerm(self.m.store, "q").save_preference(req(), "language", "zh", 0)
        with self.assertRaises(KeyError):
            LongTerm(self.m.store,"q").cleanup(req(),job)
        self.m.cleanup(req("clean"), job)
        self.assertEqual(self.m.cleanup(req(),job),job)
        self.assertEqual(self.m.delete(req("delete"), item, 4), job)
        self.assertEqual(self.m.job_status(req(),job),"done")
        for target in (item, copy):
            self.assertEqual(self.get(target).state, State.DELETED)
            self.assertIsNone(self.get(target).head)
        self.assertEqual(self.get(other).head.body, "unrelated")
        self.assertEqual(self.get(dep).state, State.SUSPENDED)
        with self.assertRaises(ConflictError):
            self.m.recheck(req(), dep, self.get(dep).lock_version)
        for table in ("memory_revisions", "memory_candidates", "operation_receipts"):
            self.assertNotIn("private-value", str(self.rows(f"SELECT * FROM {table}")))
        self.assertFalse(self.rows("PRAGMA foreign_key_check"))

    def test_cleanup_rollback(self):
        item = self.m.save_preference(req(), "language", "en", 0)
        job = self.m.delete(req(), item, 1)
        with patch("backend.memory.purge._erase_candidates", side_effect=RuntimeError("abort")):
            with self.assertRaises(RuntimeError):
                self.m.cleanup(req("retry"),job)
        self.assertEqual(self.rows("SELECT body FROM memory_revisions"), [("en",)])
        self.assertIsNone(self.get(item).head)
        self.assertEqual(self.m.job_status(req(),job),"pending")
        self.m.cleanup(req("retry"),job)
        self.assertEqual(self.rows("SELECT body FROM memory_revisions"), [("",)])

    def test_project_to_run_invalidation(self):
        from .contracts import Start
        from .runtime import RunService
        from .working import Step
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("INSERT INTO sessions(id) VALUES(1);")
        service = RunService(self.m.store, "p")
        run = service.start(req(), Start("p", 1, "v1"), (Step("report","1"),), goal_ref="g")
        item = self.publish("template", "v2")
        rid = self.get(item).head.revision_id
        service.advance(req(), run, 1, "report", "begin")
        service.advance(req(), run, 2, "report", "confirm", "artifact")
        event = self.rows("SELECT object_id FROM memory_events WHERE kind='confirm'")[0][0]
        self.m.bind_run_copy(req(), run, event, rid)
        self.m.revoke(req(), item, 1)
        self.assertEqual(self.rows("SELECT state FROM memory_objects WHERE object_id IN (SELECT object_id FROM memory_events WHERE kind='confirm')"),
                         [("suspended",)])
        self.assertEqual(self.rows("SELECT context_epoch FROM memory_scopes WHERE kind='run'"), [(1,)])
        self.m.cleanup(req(), self.m.delete(req(), item, 2))
        self.assertNotIn("artifact", str(self.rows("SELECT sanitized_json FROM memory_events WHERE kind='confirm'")))
        self.assertEqual(service.snapshot(req(), run)[1].progress[0].status, "review")
        service.finish(req(), run, 3, "interrupted")
        child = service.start(req(), Start("p", 1, "v1", "resume", run, 3),
                              (Step("report", "1"),), goal_ref="g")
        self.assertEqual(service.snapshot(req(), child)[1].progress[0].status, "review")

    def test_deleted_candidate_cannot_be_republished(self):
        draft = self.draft("x", "private-value")
        cid = self.m.submit(req(), draft)
        item = self.m.review(req(), cid, 0, "approve")
        pending = self.m.submit(req(), self.draft("x", "private-value"))
        job = self.m.delete(req(), item, 1)
        self.assertFalse(self.m.pending(req()))
        self.m.cleanup(req(), job)
        with self.assertRaises(KeyError):
            self.m.review(req(), pending, 0, "approve")
        with self.assertRaises(ConflictError):
            self.m.submit(req(), draft)
        self.assertFalse(self.rows("SELECT 1 FROM memory_candidates WHERE draft_json<>'{}'"))

    def test_correction_after_resume_invalidates_inherited_progress(self):
        from .contracts import Start
        from .runtime import RunService
        from .working import Step
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("INSERT INTO sessions(id) VALUES(1);")
        service = RunService(self.m.store, "p")
        plan = (Step("report", "1"),)
        run = service.start(req(), Start("p", 1, "v"), plan, goal_ref="g")
        item = self.publish("x", "v1")
        service.advance(req(), run, 1, "report", "begin")
        service.advance(req(), run, 2, "report", "confirm", "file")
        oid = self.rows("SELECT object_id FROM memory_events WHERE kind='confirm'")[0][0]
        self.m.bind_run_copy(req(), run, oid, self.get(item).head.revision_id)
        service.finish(req(), run, 3, "completed")
        child = service.start(req(), Start("p", 1, "v", "resume", run, 3), plan, goal_ref="g")
        self.assertTrue(service.snapshot(req(), child)[1].complete)
        cid = self.m.submit(req(), self.draft("x", "v2"))
        self.m.review(req(), cid, 0, "correct", target=item, version=2, joint=self.m.dispute(req(),cid)["snapshot"])
        self.assertEqual(service.snapshot(req(), child)[1].progress[0].status, "review")
        service.advance(req(), child, 1, "report", "confirm", "verified")
        self.assertTrue(service.snapshot(req(), child)[1].complete)

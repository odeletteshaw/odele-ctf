"""Offline contract examples for the proposed category plans, using real P1 storage.

No production task, model, platform, or memory retrieval is involved. The plans
are fixtures, not a registry for the application.
"""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from backend.db import SCHEMA
from backend.memory.contracts import ConflictError, Start, Write
from backend.memory.database import now_ms
from backend.memory.runtime import RunService
from backend.memory.transaction import Store
from backend.memory.working import Step
from scripts.migrate_memory import migrate


PLANS = {
    "ai": ("transcript", "speakers", "attribution"),
    "crypto": ("vector_ref", "format_check", "comparison"),
    "forensics": ("manifest", "source_groups", "citations"),
    "generic": ("contract_ref", "fields", "comparison"),
    "misc": ("source", "format_view", "answer_check"),
    "pwn": ("record_manifest", "timeline", "terminal_check"),
    "reverse": ("example_set", "comparison", "claims"),
    "web": ("source", "visible_text", "references"),
}


def request(operation=None):
    return Write(uuid4().hex, now_ms() + 10000, operation or uuid4().hex)


def steps(category, changed=None):
    keys = PLANS[category]
    return tuple(Step(key, "v2" if i == changed else "v1", keys[i - 1:i] if i else ())
                 for i, key in enumerate(keys))


class CategoryCheckpoints(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "checkpoints.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA)
            migrate(db)
            db.executemany("INSERT INTO sessions(id) VALUES(?)",
                           [(i,) for i in range(1, len(PLANS) + 1)])
            db.commit()
        self.service = RunService(Store(self.path), "example")

    def completed(self, session, category):
        run = self.service.start(request(), Start("example", session, "input-v1"),
                                 steps(category), goal_ref=category)
        version, state = self.service.snapshot(request(), run)
        for key in PLANS[category]:
            self.assertEqual(state.ready, (key,))
            version = self.service.advance(request(), run, version, key, "begin")
            version = self.service.advance(request(), run, version, key, "confirm",
                                           category + "/" + key)
            _, state = self.service.snapshot(request(), run)
        self.service.finish(request(), run, version, "completed")
        return run, version

    def test_session_must_be_committed_first(self):
        spec = Start("example", 99, "input-v1")
        def start():
            return self.service.start(request("start-99"), spec, steps("generic"),
                                      goal_ref="generic")
        with self.assertRaises(sqlite3.IntegrityError):
            start()
        self.assertEqual(self.service.history(request(), 99), ())
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("INSERT INTO sessions(id) VALUES(99)")
            db.commit()
        run = start()
        self.assertEqual(start(), run)
        self.assertEqual(len(self.service.history(request(), 99)), 1)

    def test_middle_revision_invalidates_dependents_after_reopen(self):
        for session, category in enumerate(PLANS, 1):
            with self.subTest(category=category):
                old, version = self.completed(session, category)
                service = RunService(Store(self.path), "example")
                spec = Start("example", session, "input-v1", "resume", old, version)
                run = service.start(request(), spec, steps(category, 1), goal_ref=category)
                v, state = service.snapshot(request(), run)
                self.assertEqual([p.status for p in state.progress],
                                 ["confirmed", "review", "review"])
                self.assertEqual([p.artifact_ref for p in state.progress],
                                 [category + "/" + PLANS[category][0], None, None])
                with self.assertRaises(ConflictError):
                    service.finish(request(), run, v, "completed")
                self.assertTrue(service.snapshot(request(), old)[1].complete)

    def test_unattributed_input_change_and_retry(self):
        for session, category in enumerate(PLANS, 1):
            with self.subTest(category=category):
                old, version = self.completed(session, category)
                spec = Start("example", session, "input-v2", "resume", old, version)
                run = self.service.start(request(), spec, steps(category), goal_ref=category)
                v, state = self.service.snapshot(request(), run)
                self.assertEqual([p.status for p in state.progress], ["review"] * 3)
                self.assertFalse(state.ready)
                self.service.finish(request(), run, v, "cancelled")
                retry = Start("example", session, "input-v2", "retry", run)
                fresh = self.service.start(request(), retry, steps(category), goal_ref=category)
                _, state = self.service.snapshot(request(), fresh)
                self.assertEqual([p.status for p in state.progress], ["pending"] * 3)
                self.assertTrue(all(p.artifact_ref is None for p in state.progress))
                self.assertEqual(state.ready, PLANS[category][:1])

    def test_unconfirmed_work_is_not_replayed(self):
        for session, category in enumerate(PLANS, 1):
            with self.subTest(category=category):
                first = PLANS[category][0]
                spec = Start("example", session, "input-v1")
                run = self.service.start(request(), spec, steps(category), goal_ref=category)
                v = self.service.advance(request(), run, 1, first, "begin")
                self.service.finish(request(), run, v, "interrupted")
                resume = Start("example", session, "input-v1", "resume", run, v)
                new = self.service.start(request(), resume, steps(category), goal_ref=category)
                v, state = self.service.snapshot(request(), new)
                self.assertEqual([p.status for p in state.progress],
                                 ["review", "pending", "pending"])
                self.assertFalse(state.ready)
                with self.assertRaises(ConflictError):
                    self.service.advance(request(), new, v, first, "begin")
                self.service.advance(request(), new, v, first, "reset_reviewed")
                self.assertEqual(self.service.snapshot(request(), new)[1].ready, (first,))

    def test_changed_category_rejected_by_distinct_goal(self):
        old, version = self.completed(1, "web")
        resume = Start("example", 1, "input-v1", "resume", old, version)
        with self.assertRaises(ConflictError):
            self.service.start(request(), resume, steps("misc"), goal_ref="misc")
        self.assertEqual(len(self.service.history(request(), 1)), 1)

    def test_combined_change_with_explicit_invalidation(self):
        for session, category in enumerate(PLANS, 1):
            with self.subTest(category=category):
                old, version = self.completed(session, category)
                resume = Start("example", session, "input-v2", "resume", old, version)
                new = self.service.start(request(), resume, steps(category, 1),
                                         goal_ref=category, invalid_steps=PLANS[category])
                _, state = self.service.snapshot(request(), new)
                self.assertEqual([p.status for p in state.progress], ["review"] * 3)
                self.assertTrue(all(p.artifact_ref is None for p in state.progress))

    def test_verdict_revision_retains_upstream_artifacts(self):
        for session, category in enumerate(PLANS, 1):
            with self.subTest(category=category):
                old, version = self.completed(session, category)
                resume = Start("example", session, "input-v1", "resume", old, version)
                new = self.service.start(request(), resume, steps(category, 2), goal_ref=category)
                _, state = self.service.snapshot(request(), new)
                self.assertEqual([p.status for p in state.progress],
                                 ["confirmed", "confirmed", "review"])
                self.assertEqual([p.artifact_ref for p in state.progress],
                                 [category + "/" + key for key in PLANS[category][:2]] + [None])

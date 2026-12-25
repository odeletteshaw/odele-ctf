import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from backend.db import SCHEMA
from scripts.migrate_memory import migrate
from .contracts import ConflictError, Proposal, Request, Start, State, Write
from .database import now_ms
from .transaction import Store


def request(op):
    return Write(uuid4().hex, now_ms()+5000, op)


class StorageTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "store.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA + "INSERT INTO sessions(id) VALUES(1);")
            migrate(db)
        self.store = Store(self.path)
        self.item = self.store.write("p", request("init"), "create", {"key": "language"},
            lambda r: r.items.create("preference", "language", "", "zh", {}),
            create_scope="project").result_ref

    def rows(self, sql):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(sql).fetchall()

    def current(self):
        with self.store.read("p", request("read")) as r:
            return r.items.get(self.item)

    def race(self, fn):
        barrier = threading.Barrier(2, timeout=5)

        def worker(i):
            old = self.current()
            barrier.wait()
            try:
                return fn(i, old.lock_version)
            except ConflictError:
                return None

        with ThreadPoolExecutor(2) as pool:
            return list(pool.map(worker, range(2)))

    def revise(self, op, expected, value):
        return self.store.write("p", request(op), "revise",
            {"item": self.item, "expected": expected, "value": value},
            lambda r: r.items.revise(self.item, expected, value, {}))

    def test_two_writers_one_winner(self):
        results = self.race(lambda i, version: self.revise(str(i), version, str(i)))
        self.assertEqual(results.count(None), 1)
        self.assertEqual(self.current().lock_version, 2)
        self.assertEqual(self.current().head.body, str(1 - results.index(None)))
        self.assertEqual(self.rows("SELECT state FROM memory_objects ORDER BY state"), [('active',), ('superseded',)])
        self.assertEqual(self.rows("SELECT count(*) FROM memory_transitions"), [(3,)])
        self.assertEqual(self.rows("SELECT count(*) FROM operation_receipts"), [(2,)])
        self.assertEqual(self.rows("SELECT context_epoch FROM memory_scopes"), [(1,)])

    def test_same_operation_replays_once_even_after_reopen(self):
        a, b = self.race(lambda i, version: self.revise("same", version, "en"))
        self.assertNotEqual(a.replayed, b.replayed)
        self.assertEqual(a.result_ref, b.result_ref)
        self.store = Store(self.path)
        self.assertTrue(self.revise("same", 1, "en").replayed)
        self.assertEqual(self.current().lock_version, 2)
        with self.assertRaises(ConflictError):
            self.revise("same", 1, "fr")
        with self.assertRaises(ConflictError):
            self.store.write("other", request("same"), "revise", {}, lambda r: None, create_scope="project")
        self.assertEqual(self.rows("SELECT scope_id FROM memory_scopes"), [("p",)])

    def test_receipt_normalization_and_invalid_result(self):
        self.store.write("p", request("order"), "test", {"b": 2, "a": 1}, lambda r: None)
        receipt = self.store.write("p", request("order"), "test", {"a": 1, "b": 2}, lambda r: self.fail())
        self.assertTrue(receipt.replayed)
        with self.assertRaises(ConflictError):
            self.store.write("p", request("order"), "other", {"a": 1, "b": 2}, lambda r: self.fail())
        with self.assertRaises(ValueError):
            self.store.write("p", request("bad"), "test", {}, lambda r: "long body with spaces")
        self.assertFalse(self.rows("SELECT * FROM operation_receipts WHERE operation_id='bad'"))

    def test_exception_after_revision_rolls_back_everything(self):
        before = self.current()

        def fail(r):
            r.items.revise(self.item, 1, "en", {})
            raise RuntimeError("after audit")

        with self.assertRaisesRegex(RuntimeError, "after audit"):
            self.store.write("p", request("retry"), "change", {}, fail)
        self.assertEqual(before, self.current())
        for table in ("memory_revisions", "memory_objects", "memory_transitions", "operation_receipts"):
            self.assertEqual(self.rows(f"SELECT count(*) FROM {table}"), [(1,)])
        self.assertEqual(self.rows("SELECT context_epoch FROM memory_scopes"), [(0,)])
        self.assertFalse(self.store.write("p", request("retry"), "change", {},
            lambda r: r.items.revise(self.item, 1, "en", {})).replayed)

    def test_candidate_review_atomic_with_revision(self):
        def submit(r):
            source = r.evidence.create_object("declaration")
            return r.candidates.submit(Proposal("fact", "key", "value", "{}", (source,)))
        cid = self.store.write("p", request("proposal"), "submit", {}, submit).result_ref

        def stale(r):
            r.candidates.decide(cid, 0, "approved", "user", "confirmed")
            return r.items.revise(self.item, 0, "stale", {})

        with self.assertRaises(ConflictError):
            self.store.write("p", request("accept"), "review", {}, stale)
        with self.store.read("p", request("read")) as r:
            self.assertEqual(r.candidates.get(cid).status, "pending")
        self.assertFalse(self.rows("SELECT * FROM consolidation_decisions"))
        def reject(r):
            r.candidates.decide(cid, 0, "rejected", "user", "duplicate")
        self.store.write("p", request("reject"), "review", {}, reject)
        with self.assertRaises(ConflictError):
            self.store.write("p", request("reject2"), "review", {}, reject)

    def test_evidence_and_dependency_rollback(self):
        rid = self.current().head.revision_id
        def add(r):
            for _ in range(2):
                src = r.evidence.create_object("declaration")
                r.evidence.attach(rid, src, "g", "support", "user")
                r.dependencies.link(rid, src, "derived_from")
            return src
        source = self.store.write("p", request("attach"), "evidence", {}, add).result_ref
        with self.store.read("p", request("read")) as r:
            self.assertEqual(r.evidence.counts(rid), {"support": 1})
            self.assertEqual(r.dependencies.affected(source), (rid,))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.write("p", request("cycle"), "link", {},
                             lambda r: r.dependencies.link(source, rid, "requires"))
        self.assertFalse(self.rows("SELECT 1 FROM operation_receipts WHERE operation_id='cycle'"))

    def test_checkpoint_partial_publish_rollback(self):
        self.store.write("r", request("start"), "start", {},
                         lambda r: r.runs.start(Start("p", 1, "v")), create_scope="run")
        eid = self.store.write("r", request("stage"), "stage", {},
                               lambda r: r.runs.stage("result", "user", {})).result_ref
        with self.assertRaises(ConflictError):
            self.store.write("r", request("bad"), "publish", {},
                             lambda r: r.runs.publish(0, (eid, eid), {}))
        self.assertEqual(self.rows("SELECT publish_seq,object_id FROM memory_events"), [(None, None)])
        self.assertFalse(self.rows("SELECT 1 FROM memory_objects WHERE scope_id='r'"))
        self.store.write("r", request("commit"), "publish", {},
                         lambda r: r.runs.publish(0, (eid,), {"done": True}))
        with self.store.read("r", request("read")) as r:
            self.assertEqual(r.runs.checkpoint().through_seq, 1)
        self.assertEqual(self.rows("PRAGMA foreign_key_check"), [])

    def test_lock_timeout_and_read_only(self):
        with closing(sqlite3.connect(self.path)) as other:
            other.execute("BEGIN IMMEDIATE")
            with self.assertRaises(TimeoutError):
                self.store.write("p", Write("req", now_ms()+60, "busy"), "busy", {}, lambda r: self.fail())
        with self.assertRaises(TimeoutError):
            self.store.write("p", Write("req", 0, "expired"), "busy", {}, lambda r: self.fail())
        with self.assertRaises(sqlite3.OperationalError):
            with self.store.read("p", Request("read", now_ms()+1000)) as r:
                r.items.revise(self.item, 1, "new", {})
        self.assertEqual(self.current().lock_version, 1)

    def test_deletion_barrier_survives_reopen(self):
        rid = self.current().head.revision_id

        def derived(r):
            item = r.items.create("fact", "derived", "", "value", {})
            r.dependencies.link(r.items.get(item).head.revision_id, rid, "requires")
            return item

        dep = self.store.write("p", request("derive"), "derive", {}, derived).result_ref
        def delete(r):
            return r.items.block(self.item, 1, State.DELETING, "user")
        job = self.store.write("p", request("delete"), "delete", {}, delete)
        self.store = Store(self.path)
        self.assertEqual(self.current().state, State.DELETING)
        self.assertIsNone(self.current().head)
        with self.store.read("p", request("read")) as r:
            self.assertEqual(r.items.get(dep).state, State.SUSPENDED)
            self.assertIsNone(r.items.get(dep).head)
        self.assertEqual(self.store.write("p", request("delete"), "delete", {}, delete).result_ref, job.result_ref)
        self.assertEqual(self.rows("SELECT job_key,status FROM memory_jobs"), [(job.result_ref, "pending")])
        with self.assertRaises(ConflictError):
            self.revise("cannot_restore", 2, "en")

    def test_failed_commit_does_not_leave_a_receipt(self):
        # A rollback-journal reader permits BEGIN IMMEDIATE but blocks COMMIT.
        applied = []
        def update(r):
            applied.append(r.items.revise(self.item, 1, "en", {}))
            return applied[0]
        with closing(sqlite3.connect(self.path)) as reader:
            reader.execute("PRAGMA journal_mode=DELETE")
            reader.execute("BEGIN")
            reader.execute("SELECT * FROM memory_items").fetchall()
            with self.assertRaises(TimeoutError):
                self.store.write("p", Write("req", now_ms()+150, "blocked"), "edit", {}, update)
        self.assertEqual(len(applied), 1)
        self.assertEqual(self.current().lock_version, 1)
        self.assertFalse(self.rows("SELECT * FROM operation_receipts WHERE operation_id='blocked'"))

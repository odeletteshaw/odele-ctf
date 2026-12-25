import multiprocessing as mp
import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from backend.db import SCHEMA
from scripts.migrate_memory import migrate
from .contracts import ConflictError, Start, Write
from .database import now_ms
from .runtime import RunService
from .transaction import Store
from .working import Step

STEPS = (Step("a", "1"), Step("b", "1"), Step("total", "1", ("a", "b")))


def req(op=None):
    return Write(uuid4().hex, now_ms()+10000, op or uuid4().hex)


def crash_writer(path, mode, pipe):
    service = RunService(Store(path), "p")
    run = service.start(req(), Start("p", 1, "v1"), STEPS, goal_ref="reports",
                        constraint_refs=("table",))
    service.advance(req(), run, 1, "a", "begin")
    service.advance(req(), run, 2, "a", "confirm", "report-a")
    service.advance(req(), run, 3, "b", "begin")
    pipe.send(run)
    if mode == "killed":
        pipe.recv()
    else:
        def abort(repos):
            version, state = repos.runs.load_working()
            event = repos.runs.stage("confirm", "host", {"key": "b"})
            repos.runs.publish(version, (event,), state.change("b", "confirm", "uncommitted").dump())
            os._exit(41)
        service.store.write(run, req("half"), "crash", {}, abort)


def restart_worker(path, old, pipe):
    service = RunService(Store(path), "p")
    orphans = service.history(req(), running_only=True)
    service.recover_orphans(req(), tuple(r.run_id for r in orphans))
    run = service.start(req(), Start("p", 1, "v1", "resume", old, 4), STEPS, goal_ref="reports")
    version, state = service.snapshot(req(), run)
    pipe.send((run, version, state))
    # Simulated operator checks the existing artifact before confirming it.
    service.advance(req(), run, version, "b", "confirm", "report-b")
    service.advance(req(), run, 2, "total", "begin")
    service.advance(req(), run, 3, "total", "confirm", "summary")
    service.finish(req(), run, 4, "completed", transcript=[{"text": "display-only"}])


class RuntimeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "run.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA + "INSERT INTO sessions(id) VALUES(1),(2);")
            migrate(db)
        self.service = RunService(Store(self.path), "p")

    def spawn(self, fn, *args):
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        proc = ctx.Process(target=fn, args=(self.path, *args, child))
        proc.start()
        child.close()

        def cleanup():
            if proc.is_alive():
                proc.kill()
            proc.join(5)
            proc.close()
            parent.close()
        self.addCleanup(cleanup)
        self.assertTrue(parent.poll(15))
        return proc, parent.recv()

    def check_restart(self, mode):
        proc, old = self.spawn(crash_writer, mode)
        if mode == "killed":
            proc.kill()
        proc.join(10)
        self.assertFalse(proc.is_alive())
        if mode == "killed":
            self.assertNotEqual(proc.exitcode, 0)
        else:
            self.assertEqual(proc.exitcode, 41)
        proc2, (run, version, state) = self.spawn(restart_worker, old)
        proc2.join(10)
        self.assertEqual(proc2.exitcode, 0)
        self.assertNotEqual(run, old)
        self.assertEqual(version, 1)
        self.assertEqual(state.constraint_refs, ("table",))
        self.assertEqual([p.status for p in state.progress], ["confirmed", "review", "pending"])
        self.assertEqual(state.progress[0].artifact_ref, "report-a")
        self.assertEqual(state.ready, ())
        self.assertTrue(self.service.snapshot(req(), run)[1].complete)
        self.assertEqual([r.status for r in self.service.history(req())], ["interrupted", "completed"])
        with self.assertRaises(ConflictError):
            self.service.advance(req(), old, 4, "b", "confirm", "late")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memory_events WHERE run_id=?", (old,)).fetchone()[0], 4)
            self.assertIsNone(db.execute("SELECT 1 FROM operation_receipts WHERE operation_id='half'").fetchone())
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

        retry = self.service.start(req(), Start("p", 1, "v1", "retry", run), STEPS, goal_ref="reports")
        _, clean = self.service.snapshot(req(), retry)
        self.assertEqual(clean.constraint_refs, ())
        self.assertEqual(clean.ready, ("a", "b"))
        self.assertTrue(all(p.status == "pending" and p.artifact_ref is None for p in clean.progress))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE sessions SET transcript='[]' WHERE id=1")
            db.commit()
            self.assertEqual(db.execute("SELECT run_id,transcript_json FROM run_transcripts").fetchall(),
                             [(run, '[{"text":"display-only"}]')])
            self.assertEqual(db.execute("SELECT kind FROM memory_events WHERE run_id=?", (retry,)).fetchall(),
                             [("retry",)])
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("DELETE FROM sessions WHERE id=1")

    def test_kill_and_process_restart(self):
        self.check_restart("killed")

    def test_exit_mid_transaction(self):
        self.check_restart("mid_commit")

    def start(self):
        return self.service.start(req("first"), Start("p", 1, "v1"), STEPS, goal_ref="reports")

    def test_changed_input_and_stale_parent(self):
        old = self.start()
        self.assertEqual(old, self.start())
        for i, step in enumerate(STEPS):
            self.service.advance(req(), old, 1+i*2, step.key, "begin")
            self.service.advance(req(), old, 2+i*2, step.key, "confirm", "result-"+step.key)
        self.service.finish(req(), old, 7, "completed")
        steps = (Step("a", "2"), *STEPS[1:])
        with self.assertRaises(ConflictError):
            self.service.start(req(), Start("p", 1, "v2", "resume", old, 5), steps, goal_ref="reports")
        new = self.service.start(req(), Start("p", 1, "v2", "resume", old, 7), steps, goal_ref="reports")
        _, state = self.service.snapshot(req(), new)
        self.assertEqual([p.status for p in state.progress], ["review", "confirmed", "review"])
        self.assertTrue(self.service.snapshot(req(), old)[1].complete)
        with self.assertRaises(ConflictError):
            self.service.finish(req(), new, 1, "completed")
        self.service.advance(req(), new, 1, "a", "reset_reviewed")
        self.assertEqual(self.service.snapshot(req(), new)[1].ready, ("a",))

    def test_selective_recovery_and_isolation(self):
        old = self.start()
        live = self.service.start(req(), Start("p", 2, "x"), STEPS, goal_ref="other")
        self.assertEqual(self.service.recover_orphans(req(), (old,)), 1)
        self.assertEqual(self.service.recover_orphans(req(), (old,)), 0)
        self.assertEqual([r.run_id for r in self.service.history(req(), running_only=True)], [live])
        self.service.finish(req(), live, 1, "cancelled")
        with self.assertRaises(ConflictError):
            self.service.start(req(), Start("p", 2, "x", "retry", old), STEPS, goal_ref="other")
        with self.assertRaises(KeyError):
            RunService(self.service.store, "other").snapshot(req(), old)
        with self.assertRaises(PermissionError):
            RunService(self.service.store, "other").start(req(), Start("other", 1, "x"), STEPS, goal_ref="x")

    def test_simultaneous_resume(self):
        old = self.start()
        self.service.finish(req(), old, 1, "failed")
        def resume(_):
            try:
                return self.service.start(req(), Start("p", 1, "v1", "resume", old, 1), STEPS, goal_ref="reports")
            except ConflictError:
                return None
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(resume, range(2))).count(None), 1)
        self.assertEqual(len(self.service.history(req())), 2)

    def test_corrupted_checkpoint_never_resumes(self):
        old = self.start()
        self.service.finish(req(), old, 1, "cancelled")
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE checkpoints SET state_json='{'")
            db.commit()
        with self.assertRaises(ConflictError):
            self.service.start(req(), Start("p", 1, "v1", "resume", old, 1), STEPS, goal_ref="reports")
        retry = self.service.start(req(), Start("p", 1, "v1", "retry", old), STEPS, goal_ref="reports")
        self.assertEqual(self.service.snapshot(req(), retry)[1].ready, ("a", "b"))

    def test_rebuild_from_committed_events_only(self):
        old = self.start()
        self.service.advance(req(), old, 1, "a", "begin")
        self.service.advance(req(), old, 2, "a", "confirm", "result")
        self.service.store.write(old, req(), "stage", {},
            lambda r: r.runs.stage("invalidate", "host", {"key": "a", "artifact_ref": None}))
        self.service.recover_orphans(req(), (old,))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("UPDATE checkpoints SET state_json='{' WHERE version>1")
            db.commit()
            version, restored = self.service.snapshot(req(), old)
            self.assertEqual(version, 3)
            self.assertEqual(restored.progress[0].artifact_ref, "result")
            db.execute("DELETE FROM memory_events WHERE publish_seq=2")
            db.commit()
        with self.assertRaises(ConflictError):
            self.service.snapshot(req(), old)

    def test_correction_and_retry_receipts(self):
        run = self.start()
        for i, step in enumerate(STEPS):
            self.service.advance(req(), run, 1+i*2, step.key, "begin")
            self.service.advance(req(), run, 2+i*2, step.key, "confirm", "result-"+step.key)
        for _ in range(2):
            self.assertEqual(self.service.advance(req("undo"), run, 7, "a", "invalidate"), 8)
        self.assertEqual([p.status for p in self.service.snapshot(req(), run)[1].progress],
                         ["review", "confirmed", "review"])
        with self.assertRaises(ConflictError):
            self.service.advance(req(), run, 7, "b", "invalidate")
        self.service.finish(req(), run, 8, "failed")
        with self.assertRaises(ValueError):
            self.service.start(req(), Start("p", 1, "v1", "retry", ""), STEPS, goal_ref="reports")

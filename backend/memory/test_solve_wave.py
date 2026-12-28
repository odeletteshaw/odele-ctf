"""R3-1 host-side test: an ordinary solve run opens one memory wave with one grant.

No API key, no worker subprocess — just the run + wave + grants plumbing. The ordinary
session run uses lifecycle's DEFAULT single ``session`` step and GOAL, mirroring what
``lifecycle.transition`` creates before the worker is spawned.
"""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from backend.db import SCHEMA
from scripts.migrate_memory import migrate

from .contracts import Request, Start, Write
from .database import now_ms
from .lifecycle import DEFAULT, GOAL
from .runtime import RunService
from .solve import active_keys, open_solve_wave, solve_policy
from .transaction import Store


def write():
    return Write(uuid4().hex, now_ms() + 10000, uuid4().hex)


def read():
    return Request(uuid4().hex, now_ms() + 5000)


class SolveWaveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "solve.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA + "INSERT INTO sessions(id) VALUES(1);")
            migrate(db)
        self.store = Store(self.path)
        self.project = "p"
        self.service = RunService(self.store, self.project)

    def _start_run(self):
        return self.service.start(write(), Start(self.project, 1, "v1"), DEFAULT, goal_ref=GOAL)

    def _attempts(self, run):
        with self.store.read(self.project, read()) as r:
            return [tuple(row) for row in r.runs.db.execute(
                "SELECT node_id, role, status FROM node_attempts WHERE run_id=? ORDER BY rowid",
                (run,)).fetchall()]

    def test_active_keys_empty_on_fresh_db(self):
        with self.store.read(self.project, read()) as r:
            self.assertEqual(active_keys(r.runs.db, self.project), ((), ()))

    def test_open_wave_returns_one_session_grant(self):
        run = self._start_run()
        server, peer, grants = open_solve_wave(self.store, self.project, run)
        try:
            self.assertEqual(len(grants), 1)
            self.assertEqual(grants[0].node, "session")
            self.assertEqual(self._attempts(run), [("session", "expert", "running")])
            # The peer is a live socket the worker would consume over the wire protocol.
            self.assertGreaterEqual(peer.fileno(), 0)
        finally:
            peer.close()
            server.close()

    def test_solve_policy_binds_session_node(self):
        run = self._start_run()
        policy = solve_policy(self.store, self.project, run)
        self.assertEqual(policy.node.node_id, "session")
        self.assertEqual(policy.node.depends_on, ())
        self.assertFalse(policy.propose)
        self.assertEqual(policy.access.project, self.project)
        self.assertEqual(policy.access.query.purpose, "solve")
        self.assertEqual(policy.access.query.stage, "session")

    def test_second_wave_raises(self):
        run = self._start_run()
        server, peer, grants = open_solve_wave(self.store, self.project, run)
        try:
            with self.assertRaises(ValueError):
                server.open_wave(write(), (solve_policy(self.store, self.project, run),))
        finally:
            peer.close()
            server.close()


if __name__ == "__main__":
    unittest.main()

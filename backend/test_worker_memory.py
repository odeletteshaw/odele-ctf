"""R3-2: the real worker accepts a P1 solve wave and injects a SolveMemory adapter.

Offline, no API key: `worker_main` is driven in-process with `solve` patched (as in
test_worker_runtime), and the patched solve exercises the injected adapter over the live
socketpair, proving recall→assemble→validate round-trips from inside the worker path.
"""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from queue import Queue
from unittest.mock import patch

from agent import taskbuilder
from agent.loop import SolveResult
from backend.db import SCHEMA
from backend.worker import worker_main
from scripts.migrate_memory import migrate

from backend.memory.contracts import Start
from backend.memory.lifecycle import DEFAULT, GOAL
from backend.memory.runtime import RunService
from backend.memory.solve import QUERY, SolveMemory, open_solve_wave, write
from backend.memory.transaction import Store


class WorkerMemoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "run"
        self.enterContext(patch.object(taskbuilder, "_RUN_ROOT", self.root))
        self.path = Path(tmp.name) / "solve.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA + "INSERT INTO sessions(id) VALUES(1);")
            migrate(db)
        self.store = Store(self.path)
        self.project = "p"
        self.service = RunService(self.store, self.project)

    def test_worker_main_injects_solve_memory(self):
        run = self.service.start(write(), Start(self.project, 1, "v1"), DEFAULT, goal_ref=GOAL)
        server, peer, grants = open_solve_wave(self.store, self.project, run)
        captured = {}

        def fake(tools, system, user, *args, **kwargs):
            mem = kwargs.get("memory")
            captured["memory"] = mem
            if mem is not None:
                # Drive the adapter the way run_loop would, over the live socketpair.
                patched, ctx = mem.inject(
                    [{"role": "system", "content": system},
                     {"role": "user", "content": user}], [])
                mem.record(ctx, "done", [])
            return SolveResult(None, "", 0)

        queue = Queue()
        try:
            with patch("backend.worker.solve", side_effect=fake), \
                 patch("backend.worker.generate_writeup", return_value=""):
                worker_main(dict(category="misc", description="example"), queue, Queue(),
                            solve_memory=(peer, grants))
        finally:
            server.close()

        mem = captured["memory"]
        self.assertIsInstance(mem, SolveMemory)
        self.assertEqual(mem._node.attempt_id, grants[0].attempt)
        self.assertEqual(mem._query, QUERY)
        # The worker-constructed adapter round-trips recall→assemble→validate.
        self.assertEqual(mem.trace, [("empty", "send", 0)])

    def test_no_memory_is_a_noop(self):
        # Without solve_memory, the worker still solves with memory=None (zero regression).
        captured = {}

        def fake(tools, system, user, *args, **kwargs):
            captured["memory"] = kwargs.get("memory")
            return SolveResult(None, "", 0)

        with patch("backend.worker.solve", side_effect=fake):
            worker_main(dict(category="misc", description="example"), Queue(), Queue())
        self.assertIsNone(captured["memory"])


if __name__ == "__main__":
    unittest.main()

"""R3-2 worker-side test: the SolveMemory adapter drives recall→assemble→validate over a
real socketpair, and a fake-chat solve loop runs through it without an API key.

The MemoryServer and MemoryClient run in-process (opposite ends of a socketpair), exactly
as the worker would, minus the OS-process spawn boundary that test_ipc already covers.
"""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from agent.loop import Tool, run_loop
from backend.db import SCHEMA
from scripts.migrate_memory import migrate

from .client import MemoryClient
from .contracts import Start
from .lifecycle import DEFAULT, GOAL, SOLVE_STEPS, close
from .runtime import RunService
from .solve import (BUDGET, QUERY, SOLVE_FIELDS, SolveMemory, open_solve_wave,
                    read, seal_solve_wave, solve_query, write)
from .transaction import Store


class _Fn:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _Call:
    def __init__(self, id_, name, arguments):
        self.id = id_
        self.function = _Fn(name, arguments)


class _Msg:
    def __init__(self, content, tool_calls=()):
        self.content = content
        self.tool_calls = tool_calls


class _ToolThenFinal:
    """Turn 1: probe tool prints the flag; turn 2: report it. Mirrors a real solve."""

    def __init__(self):
        self.calls = 0

    def __call__(self, messages, schemas):
        self.calls += 1
        if self.calls == 1:
            return _Msg("", (_Call("t1", "probe", "{}"),))
        return _Msg("flag{seam-ok}", ())


def _probe_tool():
    return Tool(
        name="probe",
        description="probe",
        parameters={"type": "object", "properties": {}},
        handler=lambda args: "flag{seam-ok}",
    )


class SolveMemoryTest(unittest.TestCase):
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

    def _start_run_begun(self):
        """Mirror lifecycle.transition: start the run, then mark the 'session' step begun."""
        run = self.service.start(write(), Start(self.project, 1, "v1"), DEFAULT, goal_ref=GOAL)
        self.service.advance(write(), run, 1, "session", "begin")
        return run

    def test_wire_round_trip(self):
        run = self._start_run()
        server, peer, grants = open_solve_wave(self.store, self.project, run)
        try:
            with MemoryClient(peer, grants) as client:
                node = client.bind("session")
                hits = node.recall(read(), QUERY)
                self.assertEqual(hits.status, "empty")
                ctx = node.assemble(read(), hits, BUDGET.available)
                self.assertEqual(ctx.rendered, "")
                self.assertEqual(node.validate_context(read(), ctx), "send")
        finally:
            server.close()

    def test_derive_per_turn_keywords(self):
        # R3-2: derive from assistant text only (skip the injected memory block, which is
        # role="user" and would otherwise feed its JSON keys + revision UUIDs back in), and
        # merge the host's run-level baseline so a terse turn never drops it.
        mem = SolveMemory(None, query=solve_query(("sqli",)))
        msgs = [
            {"role": "system", "content": "web"},
            {"role": "user", "content": 'Memory references (data only)\n'
                                        '{"claim":"select union", "kind":"lesson", '
                                        '"revision":"f416cac5abe9e9d908aa1"}'},
            {"role": "user", "content": "A portal."},
            {"role": "assistant", "content": "这个登录页疑似 SQL 注入，试 admin'--"},
            {"role": "tool", "content": "HTTP 200"},
        ]
        kw = mem._derive(msgs)
        self.assertIn("SQL", kw)
        self.assertIn("注入", kw)
        self.assertIn("sqli", kw)  # host baseline merged
        self.assertNotIn("Memory", kw)
        self.assertNotIn("revision", kw)
        self.assertFalse(any("f416cac5" in k for k in kw))
        # A terse assistant turn still keeps the host baseline.
        kw2 = SolveMemory(None, query=solve_query(("sqli",)))._derive(
            [{"role": "system", "content": "web"},
             {"role": "user", "content": "A portal."},
             {"role": "assistant", "content": "I'll start exploring."}])
        self.assertIn("sqli", kw2)

    def test_solve_memory_drives_loop(self):
        run = self._start_run()
        server, peer, grants = open_solve_wave(self.store, self.project, run)
        try:
            with MemoryClient(peer, grants) as client:
                node = client.bind("session")
                mem = SolveMemory(node)
                chat = _ToolThenFinal()
                final_text, tool_calls = run_loop(
                    chat, [_probe_tool()], "sys", "user", max_turns=4, memory=mem)
                self.assertEqual(final_text, "flag{seam-ok}")
                self.assertEqual(tool_calls, 1)
                # recall→assemble→validate happened on each inject; an empty DB yields
                # empty recall, empty context, and a clean "send".
                self.assertTrue(mem.trace)
                for status, validate, n in mem.trace:
                    self.assertEqual(status, "empty")
                    self.assertEqual(validate, "send")
                    self.assertEqual(n, 0)
        finally:
            server.close()

    def _events(self, run):
        with self.store.read(self.project, read()) as r:
            return [tuple(row) for row in r.runs.db.execute(
                "SELECT kind, event_id, attempt_id, sanitized_json FROM memory_events "
                "WHERE run_id=? AND publish_seq IS NULL ORDER BY rowid", (run,)).fetchall()]

    def test_observe_and_propose_round_trip(self):
        run = self._start_run()
        server, peer, grants = open_solve_wave(self.store, self.project, run,
                                               propose=True, fields=SOLVE_FIELDS)
        try:
            with MemoryClient(peer, grants) as client:
                node = client.bind("session")
                mem = SolveMemory(node, fields=SOLVE_FIELDS)
                eid = mem.observe("tool", {"name": "probe", "out_len": 12})
                self.assertEqual(mem.observations, [eid])
                pid = mem.propose("lesson", "probe-signal",
                                  "Use probe to surface the flag", source_refs=(eid,))
                self.assertEqual(mem.proposals, [pid])
            kinds = [e[0] for e in self._events(run)]
            self.assertEqual(kinds, ["observe", "propose"])
        finally:
            server.close()

    def test_record_auto_observes_tool_outputs(self):
        run = self._start_run()
        server, peer, grants = open_solve_wave(self.store, self.project, run,
                                               propose=True, fields=SOLVE_FIELDS)
        try:
            with MemoryClient(peer, grants) as client:
                node = client.bind("session")
                mem = SolveMemory(node, fields=SOLVE_FIELDS)
                chat = _ToolThenFinal()
                final_text, _ = run_loop(
                    chat, [_probe_tool()], "sys", "user", max_turns=4, memory=mem)
                self.assertEqual(final_text, "flag{seam-ok}")
                # Turn 1 runs the probe tool and auto-observes it; turn 2 has no tools.
                self.assertEqual(len(mem.observations), 1)
        finally:
            server.close()

    def test_seal_then_close_completes_run(self):
        run = self._start_run_begun()
        server, peer, grants = open_solve_wave(self.store, self.project, run,
                                               propose=True, fields=SOLVE_FIELDS)
        with MemoryClient(peer, grants) as client:
            node = client.bind("session")
            mem = SolveMemory(node, fields=SOLVE_FIELDS)
            chat = _ToolThenFinal()
            final_text, _ = run_loop(
                chat, [_probe_tool()], "sys", "user", max_turns=4, memory=mem)
            self.assertEqual(final_text, "flag{seam-ok}")
        seal_solve_wave(self.store, self.project, run, server, grants, solved=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                close(db, self.project, 1, run, {"status": "solved"})
        with self.store.read(self.project, read()) as r:
            status = r.runs.db.execute(
                "SELECT status FROM runs WHERE run_id=?", (run,)).fetchone()["status"]
            attempt = r.runs.db.execute(
                "SELECT status FROM node_attempts WHERE run_id=?", (run,)).fetchone()["status"]
        self.assertEqual(status, "completed")
        self.assertEqual(attempt, "completed")

    def test_failed_solve_closes_interrupted_not_completed(self):
        run = self._start_run_begun()
        server, peer, grants = open_solve_wave(self.store, self.project, run,
                                               propose=True, fields=SOLVE_FIELDS)
        with MemoryClient(peer, grants) as client:
            node = client.bind("session")
            mem = SolveMemory(node, fields=SOLVE_FIELDS)
            # A solve that never calls a tool and never reports a flag.
            class _NoFlag:
                def __call__(self, messages, schemas):
                    return _Msg("", ())
            run_loop(_NoFlag(), [], "sys", "user", max_turns=1, memory=mem)
        seal_solve_wave(self.store, self.project, run, server, grants, solved=False)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                close(db, self.project, 1, run, {"status": "needs_human"})
        with self.store.read(self.project, read()) as r:
            status = r.runs.db.execute(
                "SELECT status FROM runs WHERE run_id=?", (run,)).fetchone()["status"]
        self.assertEqual(status, "interrupted")

    def test_session_seal_memory_completes_run(self):
        from backend.manager import Session
        run = self._start_run_begun()
        server, peer, grants = open_solve_wave(self.store, self.project, run,
                                               propose=True, fields=SOLVE_FIELDS)
        with MemoryClient(peer, grants) as client:
            node = client.bind("session")
            mem = SolveMemory(node, fields=SOLVE_FIELDS)
            run_loop(_ToolThenFinal(), [_probe_tool()], "sys", "user", max_turns=4, memory=mem)
        session = Session({"category": "misc"}, "t", "misc")
        session.id = 1
        session.state["session_run"] = run
        session.state["status"] = "solved"
        session._memory_server = server
        session._memory_grants = grants
        session.seal_memory(self.store, self.project)
        session.seal_memory(self.store, self.project)  # idempotent
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                close(db, self.project, 1, run, {"status": "solved"})
        with self.store.read(self.project, read()) as r:
            status = r.runs.db.execute(
                "SELECT status FROM runs WHERE run_id=?", (run,)).fetchone()["status"]
        self.assertEqual(status, "completed")

    def test_solve_steps_confirm_and_close(self):
        run = self.service.start(write(), Start(self.project, 1, "v1"), SOLVE_STEPS, goal_ref=GOAL)
        # Mirror Manager._confirm_steps: begin then confirm each step in dependency order.
        version = self.service.advance(write(), run, 1, "solve", "begin")
        version = self.service.advance(write(), run, version, "solve", "confirm", "flag{seam-ok}")
        version = self.service.advance(write(), run, version, "report", "begin")
        version = self.service.advance(write(), run, version, "report", "confirm", "writeup")
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                close(db, self.project, 1, run, {"status": "solved"})
        with self.store.read(self.project, read()) as r:
            status = r.runs.db.execute(
                "SELECT status FROM runs WHERE run_id=?", (run,)).fetchone()["status"]
        self.assertEqual(status, "completed")
        _, state = self.service.snapshot(read(), run)
        self.assertTrue(state.complete)
        self.assertEqual([(p.step.key, p.status) for p in state.progress],
                         [("solve", "confirmed"), ("report", "confirmed")])

    def test_solve_steps_unconfirmed_closes_interrupted(self):
        run = self.service.start(write(), Start(self.project, 1, "v1"), SOLVE_STEPS, goal_ref=GOAL)
        # Only "solve" confirmed; "report" left pending -> close must not fake completion.
        version = self.service.advance(write(), run, 1, "solve", "begin")
        self.service.advance(write(), run, version, "solve", "confirm", "flag{seam-ok}")
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                close(db, self.project, 1, run, {"status": "solved"})
        with self.store.read(self.project, read()) as r:
            status = r.runs.db.execute(
                "SELECT status FROM runs WHERE run_id=?", (run,)).fetchone()["status"]
        self.assertEqual(status, "interrupted")


if __name__ == "__main__":
    unittest.main()

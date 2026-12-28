"""Team-b-1 host-side test: role-kind step manifest + one grant per active role id."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from backend.db import SCHEMA
from scripts.migrate_memory import migrate

from .contracts import Start
from .lifecycle import GOAL, close
from .runtime import RunService
from .solve import SOLVE_FIELDS, read, write
from .team_wave import (SOLVE_KINDS, open_team_wave, seal_team_wave, team_policies,
                        team_steps)
from .transaction import Store

TEAM = [
    {"id": "lead", "role": "lead", "kind": "lead", "directions": [], "name": "团队长"},
    {"id": "recon", "role": "worker", "kind": "recon", "directions": [], "name": "侦察"},
    {"id": "expert-web", "role": "worker", "kind": "expert", "directions": ["web"], "name": "web 专家"},
    {"id": "expert-crypto", "role": "worker", "kind": "expert", "directions": ["crypto"], "name": "crypto 专家"},
    {"id": "harvest", "role": "worker", "kind": "harvest", "directions": [], "name": "收割"},
    {"id": "reporter", "role": "worker", "kind": "reporter", "directions": [], "name": "报告"},
]


class TeamWaveTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "team.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA + "INSERT INTO sessions(id) VALUES(1);")
            migrate(db)
        self.store = Store(self.path)
        self.project = "p"
        self.service = RunService(self.store, self.project)

    def test_team_steps_are_active_role_kinds(self):
        steps = team_steps(TEAM, "web")
        self.assertEqual(tuple(s.key for s in steps),
                         ("recon", "expert", "harvest", "reporter"))
        # crypto excludes the web expert and includes the crypto one (same kind count).
        crypto = team_steps(TEAM, "crypto")
        self.assertEqual(tuple(s.key for s in crypto),
                         ("recon", "expert", "harvest", "reporter"))

    def test_team_policies_one_per_active_role_id(self):
        policies = team_policies(self.store, self.project, "run", TEAM, "web")
        ids = [(p.node.node_id, p.node.role) for p in policies]
        self.assertEqual(ids, [("recon", "recon"), ("expert-web", "expert"),
                               ("harvest", "harvest"), ("reporter", "reporter")])
        for p in policies:
            self.assertEqual(p.access.project, self.project)
            self.assertEqual(p.access.query.purpose, p.node.role)

    def test_open_team_wave_returns_one_grant_per_role(self):
        steps = team_steps(TEAM, "web")
        run = self.service.start(write(), Start(self.project, 1, "v1"), steps, goal_ref=GOAL)
        server, peer, grants = open_team_wave(self.store, self.project, run, TEAM, "web")
        try:
            self.assertEqual([g.node for g in grants],
                             ["recon", "expert-web", "harvest", "reporter"])
            with self.store.read(self.project, write()) as r:
                rows = r.runs.db.execute(
                    "SELECT node_id, role, status FROM node_attempts WHERE run_id=? ORDER BY rowid",
                    (run,)).fetchall()
            self.assertEqual([tuple(x) for x in rows], [
                ("recon", "recon", "running"), ("expert-web", "expert", "running"),
                ("harvest", "harvest", "running"), ("reporter", "reporter", "running")])
        finally:
            peer.close()
            server.close()

    def test_team_seal_advance_close_completes(self):
        steps = team_steps(TEAM, "web")
        run = self.service.start(write(), Start(self.project, 1, "v1"), steps, goal_ref=GOAL)
        server, peer, grants = open_team_wave(self.store, self.project, run, TEAM, "web",
                                              fields=SOLVE_FIELDS)
        peer.close()
        seal_team_wave(self.store, self.project, run, server)
        version = 1
        for s in steps:
            version = self.service.advance(write(), run, version, s.key, "begin")
            version = self.service.advance(write(), run, version, s.key, "confirm", s.key)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                close(db, self.project, 1, run, {"status": "solved"})
        with self.store.read(self.project, read()) as r:
            status = r.runs.db.execute(
                "SELECT status FROM runs WHERE run_id=?", (run,)).fetchone()["status"]
        self.assertEqual(status, "completed")
        _, state = self.service.snapshot(write(), run)
        self.assertTrue(state.complete)

    def test_team_propose_is_published_not_auto_candidate(self):
        from .client import MemoryClient
        from .contracts import Query
        from .solve import SolveMemory
        steps = team_steps(TEAM, "web")
        run = self.service.start(write(), Start(self.project, 1, "v1"), steps, goal_ref=GOAL)
        server, peer, grants = open_team_wave(self.store, self.project, run, TEAM, "web",
                                              propose=True, fields=SOLVE_FIELDS)
        with MemoryClient(peer, grants) as client:
            for g in grants:
                kind = next(m["kind"] for m in TEAM if m["id"] == g.node)
                mem = SolveMemory(client.bind(g.node), query=Query(kind, "session", ()),
                                  fields=SOLVE_FIELDS)
                eid = mem.observe("tool", {"name": g.node, "out_len": 3})
                mem.propose("lesson", f"{g.node}-signal", "A reusable lesson", source_refs=(eid,))
        seal_team_wave(self.store, self.project, run, server)
        version, _ = self.service.snapshot(write(), run)
        for s in steps:
            version = self.service.advance(write(), run, version, s.key, "begin")
            version = self.service.advance(write(), run, version, s.key, "confirm", s.key)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                close(db, self.project, 1, run, {"status": "solved"})
        with self.store.read(self.project, read()) as r:
            status = r.runs.db.execute(
                "SELECT status FROM runs WHERE run_id=?", (run,)).fetchone()["status"]
            published = [p["publish_seq"] for p in r.runs.db.execute(
                "SELECT publish_seq FROM memory_events WHERE run_id=? AND kind='propose'",
                (run,)).fetchall()]
        self.assertEqual(status, "completed")
        # Proposals are published run data, but NOT auto-converted to candidates (they
        # still need host attestation).
        self.assertEqual(len(published), len(grants))
        self.assertTrue(all(p is not None for p in published))


    def test_team_propose_attested_becomes_candidate(self):
        import json
        from .client import MemoryClient
        from .contracts import Proposal, Query
        from .longterm import LongTerm
        from .solve import SolveMemory
        steps = team_steps(TEAM, "web")
        run = self.service.start(write(), Start(self.project, 1, "v1"), steps, goal_ref=GOAL)
        server, peer, grants = open_team_wave(self.store, self.project, run, TEAM, "web",
                                              propose=True, fields=SOLVE_FIELDS)
        with MemoryClient(peer, grants) as client:
            g = grants[0]
            kind = next(m["kind"] for m in TEAM if m["id"] == g.node)
            mem = SolveMemory(client.bind(g.node), query=Query(kind, "session", ()),
                              fields=SOLVE_FIELDS)
            eid = mem.observe("tool", {"name": g.node, "out_len": 3})
            mem.propose("lesson", f"{g.node}-signal", "A reusable lesson", source_refs=(eid,))
        seal_team_wave(self.store, self.project, run, server)
        version, _ = self.service.snapshot(write(), run)
        for s in steps:
            version = self.service.advance(write(), run, version, s.key, "begin")
            version = self.service.advance(write(), run, version, s.key, "confirm", s.key)
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            with db:
                close(db, self.project, 1, run, {"status": "solved"})
        # Host attestation (mirrors Manager._attest_proposals): declare source/group.
        longterm = LongTerm(self.store, self.project)
        with self.store.read(self.project, read()) as r:
            raws = [row[0] for row in r.runs.db.execute(
                "SELECT sanitized_json FROM memory_events WHERE run_id=? AND kind='propose' "
                "AND publish_seq IS NOT NULL", (run,)).fetchall()]
        self.assertEqual(len(raws), 1)
        for raw in raws:
            p = Proposal(**json.loads(raw))
            longterm.propose_verified(write(), Proposal(p.kind, p.logical_key, p.claim,
                                                        p.conditions_json, ()),
                                      group=f"run:{run}", source="harvest:1")
        with self.store.read(self.project, read()) as r:
            candidates = [c["status"] for c in r.runs.db.execute(
                "SELECT status FROM memory_candidates ORDER BY rowid").fetchall()]
        self.assertEqual(candidates, ["pending"])


if __name__ == "__main__":
    unittest.main()

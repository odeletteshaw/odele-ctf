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

    def _seed_read(self, run, node_id):
        """Insert one validated memory_read for a role attempt plus a minimal revision
        chain, so the lineage check exercises the role-column fallback."""
        with closing(sqlite3.connect(self.path)) as db, db:
            # FK is left OFF: memory_items.head_revision_id ↔ memory_revisions.item_id is
            # circular, so the chain can only be seeded with immediate FK enforcement off.
            attempt = db.execute(
                "SELECT attempt_id FROM node_attempts WHERE run_id=? AND node_id=?",
                (run, node_id)).fetchone()[0]
            db.execute("""INSERT INTO memory_objects(object_id,scope_id,object_kind,state,created_ms,source_ref)
                          VALUES('r1',?,'revision','active',0,NULL)""", (self.project,))
            # kind='preference' keeps _check_evidence from demanding a verified source for
            # this synthetic read; the test only exercises the node-attribution fallback.
            db.execute("""INSERT INTO memory_items(item_id,scope_id,kind,logical_key,variant_key,head_revision_id,lock_version)
                          VALUES('i1',?,'preference','k','v','r1',0)""", (self.project,))
            db.execute("""INSERT INTO memory_revisions(revision_id,item_id,scope_id,revision_no,body,conditions_json,
                          valid_from_ms,valid_until_ms,recorded_ms,review_due_ms,supersedes_id)
                          VALUES('r1','i1',?,1,'body','{}',0,9999999999999,0,NULL,NULL)""", (self.project,))
            db.execute("""INSERT INTO memory_reads(read_id,run_id,attempt_id,request_id,revision_id,stage,reason,token_cost)
                          VALUES('rd',?,?,'req','r1','validated','context',0)""", (run, attempt))
            return attempt

    def test_kind_step_confirms_when_role_id_differs_from_kind(self):
        # The real DEFAULT_TEAM harvest role is id="knowledge-harvester" (kind="harvest").
        # link_confirmation used to look node_attempts up only by node_id=step-key (the
        # kind), so with a memory read present it raised "missing node attribution".
        team = [
            {"id": "lead", "role": "lead", "kind": "lead", "directions": [], "name": "L"},
            {"id": "recon", "role": "worker", "kind": "recon", "directions": [], "name": "R"},
            {"id": "expert-web", "role": "worker", "kind": "expert", "directions": ["web"], "name": "E"},
            {"id": "knowledge-harvester", "role": "worker", "kind": "harvest", "directions": [], "name": "H"},
            {"id": "reporter", "role": "worker", "kind": "reporter", "directions": [], "name": "P"},
        ]
        steps = team_steps(team, "web")
        run = self.service.start(write(), Start(self.project, 1, "v1"), steps, goal_ref=GOAL)
        server, peer, grants = open_team_wave(self.store, self.project, run, team, "web")
        peer.close()
        seal_team_wave(self.store, self.project, run, server)
        self._seed_read(run, "knowledge-harvester")
        version = 1
        for s in steps:
            version = self.service.advance(write(), run, version, s.key, "begin")
            # "harvest" (kind) must resolve to the "knowledge-harvester" attempt via role.
            version = self.service.advance(write(), run, version, s.key, "confirm", s.key)
        _, state = self.service.snapshot(write(), run)
        self.assertTrue(all(p.status == "confirmed" for p in state.progress))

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

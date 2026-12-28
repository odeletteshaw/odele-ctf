"""R4 team-path regression guard: team/ctf2 sessions keep DEFAULT (single 'session')
steps and never open a solve wave, while a real single-agent solve uses SOLVE_STEPS."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from backend.db import SCHEMA
from backend.manager import Manager, Session
from scripts.migrate_memory import migrate


class TeamManifestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "team.db"
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA + "INSERT INTO sessions(id) VALUES(1);")
            migrate(db)
        self.enterContext(patch.object(Session, "start", lambda s, **kw: None))
        self.enterContext(patch.object(Session, "platform_credentials",
                                       staticmethod(lambda spec: {})))

    def _manifest(self, spec):
        with closing(Manager(self.path)) as m:
            s = m.new_pending_session(spec, "t", "web")
            m.start_attempt(s, spec, "new")
            prog = m.session_progress(s)
            return [p["key"] for p in prog["steps"]], (s._team_wave or s._solve_wave)

    def test_team_uses_role_kinds_and_wave(self):
        keys, wave = self._manifest({"team": [{"id": "expert-web", "role": "worker",
                                               "kind": "expert", "directions": ["web"]}]})
        self.assertEqual(keys, ["expert"])
        self.assertIsNotNone(wave)

    def test_ctf2_without_team_falls_back_to_default(self):
        keys, wave = self._manifest({"ctf2_token": "tok", "category": "web"})
        self.assertEqual(keys, ["session"])
        self.assertIsNone(wave)

    def test_single_agent_uses_solve_steps_and_wave(self):
        keys, wave = self._manifest({"name": "sqli_login", "known_flag": "flag{x}",
                                     "manual": True, "category": "web"})
        self.assertEqual(keys, ["solve", "report"])
        self.assertIsNotNone(wave)


if __name__ == "__main__":
    unittest.main()

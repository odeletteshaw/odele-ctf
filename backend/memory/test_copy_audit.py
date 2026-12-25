"""Synthetic copy audit. No model, session workers or live settings."""
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest

from backend.db import SCHEMA
from scripts.memory_copy_audit import audit
from scripts.migrate_memory import digest, readonly


class CopyAuditTest(unittest.TestCase):
    def test_restore_and_preserve(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source,output = root/"source.db",root/"private"
        with closing(sqlite3.connect(source)) as db,db:
            db.executescript(SCHEMA)
            db.execute("INSERT INTO sessions(id,transcript) VALUES(1,'[123]')")
            db.execute("INSERT INTO memories(id,content) VALUES(9,'sample')")
            db.execute("INSERT INTO settings VALUES('sample','private-setting')")
            db.executemany("INSERT INTO lessons(id,signal,action,embedding) VALUES(?,'s','a',?)",
                           [(i,bytes([i])) for i in range(40)])
            original = digest(db)
        report = audit(source,output)
        self.assertTrue(report["live_matches_snapshot"])
        self.assertEqual(report["restart"],"ok")
        self.assertEqual(report["reconciliation"]["lessons"]["quarantined"],40)
        self.assertEqual(report["reconciliation"]["memories"]["quarantined"],1)
        self.assertNotIn('private-setting',(output/"verification.json").read_text())
        self.assertEqual(output.stat().st_mode & 0o077,0)
        for path in [source,output/"original.db"]:
            with readonly(path) as db:
                self.assertEqual(digest(db),original)
        for filename in ("original.db","candidate.db"):
            self.assertEqual((output/filename).stat().st_mode & 0o077,0)
        with self.assertRaises(FileExistsError):
            audit(source,output)

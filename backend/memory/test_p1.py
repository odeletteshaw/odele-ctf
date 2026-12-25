import sqlite3
import tempfile
import unittest
from pathlib import Path

from backend.db import SCHEMA
from backend.memory.contracts import Start, State
from scripts.migrate_memory import migrate, rehearse


class MemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "input.db"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript(SCHEMA + """
            INSERT INTO sessions(id) VALUES(1);
            INSERT INTO lessons(id,count) VALUES(1,99);
            INSERT INTO memories(id) VALUES(1);
        """)

    def test_rehearse(self):
        original = self.path.read_bytes()
        self.assertEqual(rehearse(self.path)["quarantined"], 2)
        out = self.path.with_name("new.db")
        rehearse(self.path, out)
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        self.assertFalse(rehearse(out)["created"])
        with self.assertRaises(FileExistsError):
            rehearse(self.path, out)
        self.assertEqual(original, self.path.read_bytes())

    def test_atomic_failure(self):
        self.db.execute("CREATE TABLE memory_reads(x)")
        with self.assertRaises(sqlite3.OperationalError):
            migrate(self.db)
        self.assertFalse(self.db.execute("SELECT 1 FROM sqlite_master WHERE name='runs'").fetchone())

    def test_schema_drift(self):
        migrate(self.db)
        self.db.execute("DROP TRIGGER deps_acyclic")
        with self.assertRaisesRegex(ValueError, "incomplete"):
            migrate(self.db)

    def test_deleted_id(self):
        migrate(self.db)
        self.db.executescript("""
            DELETE FROM lessons;
            UPDATE legacy_map SET status='deleted' WHERE source_table='lessons';
        """)
        self.assertEqual(migrate(self.db)["quarantined"], 1)
        self.db.executescript("INSERT INTO lessons(id) VALUES(1);")
        with self.assertRaises(ValueError):
            migrate(self.db)

    def test_foreign_keys_and_cycle(self):
        migrate(self.db)
        self.db.executescript("""
            INSERT INTO memory_scopes VALUES('p','project',0),('r','run',0);
            INSERT INTO runs(run_id,project_id,session_id,mode,status,input_revision,started_ms)
                VALUES('r','p',1,'new','running','v',0);
            INSERT INTO memory_objects(object_id,scope_id,object_kind,state,created_ms)
                VALUES ('a','p','revision','active',0),('b','p','revision','active',0),
                       ('c','p','revision','active',0),('d','r','observation','active',0);
            INSERT INTO memory_events(run_id,event_id,kind,actor,sanitized_json,created_ms,publish_seq,object_id)
                VALUES('r','e','test','user','{}',0,1,'d');
            INSERT INTO checkpoints VALUES('r',1,1,'{}',1,0);
            INSERT INTO memory_items VALUES ('i','p','fact','k','v',NULL,0),('j','p','fact','k','w',NULL,0);
            INSERT INTO memory_revisions(revision_id,item_id,scope_id,revision_no,body,conditions_json,valid_from_ms,recorded_ms)
                VALUES('a','i','p',1,'abc','{}',0,0);
            UPDATE memory_items SET head_revision_id='a' WHERE item_id='i';
            INSERT INTO context_dependencies VALUES ('a','b','requires'),('b','c','derived_from');
        """)
        for sql in ["UPDATE memory_items SET head_revision_id='a' WHERE item_id='j'",
                    "INSERT INTO context_dependencies VALUES('c','a','requires')",
                    "INSERT INTO checkpoints VALUES('r',2,2,'{}',1,1)"]:
            with self.subTest(sql=sql), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(sql)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_contract(self):
        Start("p", 1, "v", "resume", "r", 1)
        with self.assertRaises(ValueError):
            Start("p", 1, "v", "retry", "r", 1)
        migrate(self.db)
        for state in State:
            self.db.execute("INSERT INTO memory_scopes VALUES(?, 'project',0)", (state,))
            self.db.execute("INSERT INTO memory_objects VALUES(?,?,'revision',?,0,NULL)", (state, state, state))

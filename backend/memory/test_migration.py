"""Offline cutover drills. Never open the user's configured databases."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.db import SCHEMA
from scripts.migrate_memory import DDL, migrate, recover, rehearse, readonly, resume_p1
from .audit import inventory
from .contracts import ConflictError, Proposal, Write
from .database import now_ms
from .longterm import LongTerm
from .switch import mode
from .transaction import Store


def req():
    return Write(uuid4().hex, now_ms()+5000, uuid4().hex)


class MigrationTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.dict(os.environ, ODELE_MEMORY_MODE='auto'))
        root = Path(tmp.name)
        self.source = root/'old.db'
        self.copy = root/'new.db'
        self.out = root/'recovered.db'
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript(SCHEMA + """
                INSERT INTO sessions(id,state) VALUES(1,'{}');
                INSERT INTO settings VALUES('secret','private-value');
                INSERT INTO memories(id,content) VALUES(-3,'private-value'),(4,''),(8,'old');
                INSERT INTO lessons(id,signal,action,embedding) VALUES(7,'old','raw',x'0001'),(12,'x','y',NULL);
            """)

    def publish(self):
        rehearse(self.source, self.copy)
        self.mm = LongTerm(Store(self.copy),'p')
        p = Proposal("lesson","key","sanitized","{}",())
        cid = self.mm.propose_verified(req(),p,"input","source",7)
        return self.mm.review(req(),cid,0,"approve")

    def test_inventory_and_verified_rollback(self):
        before = self.source.read_bytes()
        report = rehearse(self.source, self.copy, batch_size=2, drill=True)
        self.assertNotIn('private-value',json.dumps(report))
        self.assertEqual(report["inventory"]["memories"]["anomalies"]["empty_content"],1)
        self.assertEqual(report["inventory"]["lessons"]["anomalies"]["missing_embedding"],1)
        self.assertEqual(report["rollback"],'legacy')
        self.assertEqual(report["batches"],3)
        self.assertEqual((report["before"],report["after"],report["restart"]),('legacy','p1','ok'))
        self.assertEqual(self.source.read_bytes(),before)
        self.assertEqual(recover(self.copy,self.source,self.out),'legacy')
        with readonly(self.copy) as new, readonly(self.out) as restored:
            self.assertEqual((mode(new),mode(restored)),('p1','legacy'))
            self.assertEqual(inventory(new),inventory(restored))
        with self.assertRaises(FileExistsError):
            recover(self.copy,self.source,self.out)

    def test_wrong_backup_fails_closed(self):
        rehearse(self.source,self.copy)
        with closing(sqlite3.connect(self.source)) as db, db:
            db.execute("UPDATE settings SET value='drift'")
        with self.assertRaisesRegex(ValueError,"wrong rollback"):
            recover(self.copy,self.source,self.out)
        self.assertFalse(self.out.exists())

    def interrupt(self):
        def fail(batch):
            if batch == 1:
                raise InterruptedError
        with closing(sqlite3.connect(self.source)) as db:
            with self.assertRaises(InterruptedError):
                migrate(db,batch_size=2,after_batch=fail)
            self.assertEqual(mode(db),'off')
            self.assertEqual(db.execute("SELECT count(*) FROM legacy_map").fetchone()[0],2)
        with self.assertRaises(RuntimeError):
            with Store(self.source).read('p',req()):
                self.fail("incomplete copy became readable")

    def test_restart_from_committed_batch(self):
        self.interrupt()
        with closing(sqlite3.connect(self.source)) as db:
            seen = []
            first = migrate(db,batch_size=2,after_batch=seen.append)
            self.assertEqual(seen,[2,3])
            self.assertEqual(first["quarantined"],5)
            self.assertEqual(mode(db),'p1')
            self.assertEqual(first,migrate(db))
            self.assertEqual(db.execute("SELECT count(*) FROM memory_sources").fetchone()[0],0)

    def test_resume_rejects_unprocessed_drift(self):
        self.interrupt()
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript("UPDATE lessons SET action='other' WHERE id=12")
            with self.assertRaisesRegex(ValueError,"source changed"):
                migrate(db)
            self.assertEqual(mode(db),'off')

    def test_rejects_content_drift_and_disallows_id_reuse_cleanup(self):
        item = self.publish()
        with closing(sqlite3.connect(self.copy)) as db:
            db.executescript("UPDATE lessons SET embedding=x'0203' WHERE id=7")
            with self.assertRaisesRegex(ValueError,"content drift"):
                migrate(db)
        job = self.mm.delete(req(),item,1)
        with self.assertRaises(ConflictError):
            self.mm.cleanup(req(),job)
        self.assertEqual(self.mm.job_status(req(),job),'pending')
        with self.assertRaises(ValueError):
            recover(self.copy,self.source,self.out)
        self.assertFalse(self.out.exists())

    def test_pending_delete_and_marker_survive_recovery(self):
        item = self.publish()
        self.mm.revoke(req(),item,1)
        self.assertEqual(recover(self.copy,self.source,self.out),'recovery')
        restored = LongTerm(Store(self.out),'p')
        self.assertIsNone(restored.get(req(),item).head)
        job = restored.delete(req(),item,2)
        second = self.out.with_name('pending.db')
        self.assertEqual(recover(self.out,self.source,second),'recovery')
        after = LongTerm(Store(second),'p')
        self.assertEqual(after.pending_deletions(req()),(job,))
        released = self.out.with_name("released.db")
        with self.assertRaisesRegex(ValueError, "pending deletions"):
            resume_p1(second,released)
        self.assertFalse(released.exists())
        after.cleanup(req(),job)
        final = self.out.with_name('final.db')
        self.assertEqual(recover(second,self.source,final),'recovery')
        resume_p1(final,released)
        with readonly(released) as db:
            self.assertEqual(mode(db),'p1')
            self.assertEqual(db.execute("SELECT count(*) FROM legacy_map WHERE status='deleted'").fetchone()[0],1)
        report = rehearse(final,drill=True)
        self.assertEqual(report['reconciliation']['lessons'],
                         dict(frozen=2,mapped=0,quarantined=1,rejected=0,deleted=1))
        with closing(sqlite3.connect(final)) as db:
            self.assertEqual(mode(db),'recovery')
            self.assertEqual(db.execute("SELECT id FROM lessons").fetchall(),[(12,)])
            with self.assertRaises(sqlite3.IntegrityError), db:
                db.execute("DELETE FROM legacy_map WHERE status='deleted'")
            with self.assertRaises(sqlite3.IntegrityError), db:
                db.execute("UPDATE legacy_map SET status='quarantined' WHERE status='deleted'")
            db.executescript("INSERT INTO lessons(id) VALUES(7)")
            with self.assertRaises(ValueError):
                migrate(db)

    def test_post_cutover_write_keeps_newest_state(self):
        rehearse(self.source,self.copy)
        mm = LongTerm(Store(self.copy),'p')
        item = mm.save_preference(req(),"style","compact",0)
        self.assertEqual(recover(self.copy,self.source,self.out),'recovery')
        self.assertEqual(LongTerm(Store(self.out),'p').get(req(),item).head.body,'compact')
        with readonly(self.out) as db, patch.dict(os.environ,ODELE_MEMORY_MODE="legacy"):
            self.assertEqual(mode(db),'off')

    def test_existing_v1_with_marker(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript(DDL.read_text())
            with db:
                db.execute("INSERT INTO schema_migrations VALUES(1,?,0,'original')",
                           (hashlib.sha256(DDL.read_bytes()).hexdigest(),))
                for table in ("memories","lessons"):
                    db.execute(f"INSERT INTO legacy_map SELECT 'original','{table}',id,'quarantined',NULL FROM {table}")
                db.execute("UPDATE legacy_map SET status='deleted' WHERE legacy_id=7")
                db.execute("DELETE FROM lessons WHERE id=7")
            report = migrate(db)
            self.assertEqual(report['source_id'],'original')
            self.assertEqual(report['reconciliation']['lessons']['deleted'],1)
            self.assertEqual(migrate(db),report)

    def test_dangling_target_and_unexpected_source(self):
        rehearse(self.source,self.copy)
        with closing(sqlite3.connect(self.copy)) as db:
            db.executescript("UPDATE legacy_map SET status='mapped',target_ref='missing' WHERE legacy_id=7")
            with self.assertRaisesRegex(ValueError,"unapproved"):
                migrate(db)
            db.executescript("INSERT INTO legacy_map VALUES('other','lessons',7,'quarantined',NULL)")
            with self.assertRaisesRegex(ValueError,"unexpected migration source"):
                migrate(db)

    def test_mid_batch_abort_does_not_advance_cursor(self):
        self.interrupt()
        with closing(sqlite3.connect(self.source)) as db:
            db.executescript("""CREATE TRIGGER interrupt_mapping BEFORE INSERT ON legacy_map
                BEGIN SELECT RAISE(ABORT,'test fault'); END;""")
            with self.assertRaises(sqlite3.IntegrityError):
                migrate(db, batch_size=1)
            self.assertEqual(db.execute("SELECT count(*) FROM migration_manifest").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT batches FROM migration_snapshot").fetchone()[0],1)
            db.executescript("DROP TRIGGER interrupt_mapping")
            self.assertEqual(migrate(db,batch_size=1)["batches"],4)

    def test_all_four_statuses_and_independent_sources(self):
        self.publish()
        with closing(sqlite3.connect(self.copy)) as db:
            db.executescript("""
                UPDATE legacy_map SET status='rejected' WHERE legacy_id=4;
                DELETE FROM memories WHERE id=8;
                UPDATE legacy_map SET status='deleted' WHERE legacy_id=8;
            """)
            report = migrate(db)
            self.assertEqual(report["reconciliation"]["lessons"]["mapped"],1)
            self.assertEqual(report["reconciliation"]["memories"],
                             dict(frozen=3,quarantined=1,rejected=1,deleted=1,mapped=0))
        self.assertNotEqual(report["source_id"],rehearse(self.source)["source_id"])

    def test_wal_snapshot_and_stale_sidecar(self):
        with closing(sqlite3.connect(self.source)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("INSERT INTO lessons(id) VALUES(15)")
            self.assertEqual(rehearse(self.source)["rows"]["lessons"],3)
            self.copy.with_name(self.copy.name+"-wal").touch()
            with self.assertRaises(FileExistsError):
                rehearse(self.source,self.copy)
            self.assertFalse(self.copy.exists())

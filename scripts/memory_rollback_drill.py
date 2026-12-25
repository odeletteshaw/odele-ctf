"""Rollback and canary-stop rehearsal in an isolated private directory."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

if not __package__:
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from backend.db import SCHEMA
from backend.memory.audit import digest
from backend.memory.contracts import Proposal
from backend.memory.longterm import LongTerm
from backend.memory.switch import mode
from backend.memory.transaction import Store
from scripts.evaluate_memory import req
from scripts.migrate_memory import readonly, recover, rehearse, resume_p1


def require(ok, name):
    if not ok:
        raise RuntimeError(name)


def drill():
    started = time.monotonic()
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        original,live,old,degraded,ready = [root/f"{x}.db" for x in ("original","live","old","recovery","ready")]
        with closing(sqlite3.connect(original)) as db:
            db.executescript(SCHEMA+"INSERT INTO lessons(id,signal,action) VALUES(1,'demo','demo');")
        with readonly(original) as db:
            frozen = digest(db)
        rehearse(original,live)
        require(recover(live,original,old)=="legacy","rollback prior to writes")
        with readonly(old) as db:
            require(digest(db)==frozen,"restored database mismatch")

        owner = LongTerm(Store(live),"demo")
        saved = owner.save_preference(req(),"format","plain",0)
        paused = owner.save_preference(req(),"layout","simple",0)
        owner.revoke(req(),paused,1)
        proposal = Proposal("lesson","forms","Use numbered forms.","{}",())
        cid = owner.propose_verified(req(),proposal,"source","review",1)
        item = owner.review(req(),cid,0,"approve")
        job = owner.delete(req(),item,1)

        # Inject a storage error on the working copy only. The cleanup transaction must roll back.
        with closing(sqlite3.connect(live)) as db:
            db.executescript("""CREATE TRIGGER fault BEFORE DELETE ON lessons BEGIN
                SELECT RAISE(ABORT,'simulated failure'); END;""")
        try:
            owner.cleanup(req(),job)
        except sqlite3.IntegrityError:
            pass
        else:
            raise RuntimeError("cleanup unexpectedly committed")
        with closing(sqlite3.connect(live)) as db:
            db.executescript("DROP TRIGGER fault;")
        require(owner.job_status(req(),job)=="pending","lost deletion on failure")
        require(recover(live,original,degraded)=="recovery","post-write fallback to old data")
        with readonly(degraded) as db:
            require(mode(db,requested="p1")=="recovery" and mode(db,requested="legacy")=="off",
                    "recovery bypass")
        try:
            resume_p1(degraded,ready)
        except ValueError:
            require(not ready.exists(),"published incomplete copy")
        else:
            raise RuntimeError("pending cleanup did not block release")
        restored = LongTerm(Store(degraded),"demo")
        require(restored.pending_deletions(req())==(job,),"job mismatch")
        restored.cleanup(req(),job)
        result = resume_p1(degraded,ready)
        require(result["reconciliation"]["lessons"]["deleted"]==1,"tombstone mismatch")
        final = LongTerm(Store(ready),"demo")
        require(final.get(req(),saved).head.body=="plain" and final.get(req(),paused).state=="revoked"
                and final.get(req(),item).state=="deleted","rollback lost state")
        with readonly(original) as db:
            require(digest(db)==frozen,"source changed")
        return dict(passed=True, before_write="legacy", after_write="recovery",
                    failed_cleanup_rolled_back=True, premature_release_blocked=True,
                    revocation_preserved=True, post_write_preserved=True, tombstones=1,
                    original_unchanged=True, elapsed_ms=round(1000*(time.monotonic()-started)))


if __name__=="__main__":
    print(json.dumps(drill(),indent=2))

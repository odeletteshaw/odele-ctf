"""R2 local-only migration. Output must be a new private directory outside the source."""
import sys
from contextlib import closing
from pathlib import Path
import argparse
import json
import sqlite3
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.memory.audit import LEGACY, digest, integrity, inventory, tables
from backend.memory.switch import mode
from scripts.migrate_memory import backup, readonly, recover, rehearse, resume_p1


def verify(condition, message):
    if not condition:
        raise ValueError(message)


def audit(source, output):
    source = source.resolve(strict=True)
    output.mkdir(mode=0o700,exist_ok=False)
    original = output/"original.db"
    candidate = output/"candidate.db"
    # Hold the live read transaction only for the SQLite online backup.
    with readonly(source) as live:
        verify(mode(live,requested="auto")=="legacy","expected a legacy source")
        backup(live,original)
    with readonly(original) as frozen:
        integrity(frozen)
        version = frozen.execute("PRAGMA user_version").fetchone()[0]
        baseline = digest(frozen)
        names = sorted(t for t in tables(frozen) if not t.startswith("sqlite_"))
        signatures = {t:digest(frozen,[t]) for t in names}
        before = inventory(frozen)

    result = rehearse(original,candidate,batch_size=32,drill=True)
    verify(result["repeat"]=="ok" and result["rollback"]=="legacy","rehearsal failed")
    with readonly(candidate) as db:
        verify(mode(db,requested="auto")=="p1","unexpected target")
        schema = db.execute("SELECT version FROM schema_migrations").fetchone()[0]
        for t,signature in signatures.items():
            verify(digest(db,[t])==signature,"original table changed: "+t)
        for t in LEGACY:
            if before[t]:
                verify(result["reconciliation"][t]["quarantined"]==before[t]["rows"],
                       "legacy quarantine mismatch")
        migrated = digest(db)

    with tempfile.TemporaryDirectory(dir=output) as scratch:
        changed,frozen,ready = (Path(scratch)/x for x in ("changed.db","recovery.db","ready.db"))
        with readonly(candidate) as db:
            backup(db,changed)
        # Simulate a post-migration setting-independent write on a throwaway copy.
        with closing(sqlite3.connect(changed)) as db, db:
            db.execute("INSERT INTO folders(name) VALUES(?)",("copy-audit-"+result["source_id"],))
            after = digest(db)
        verify(after!=migrated,"missing drill write")
        verify(recover(changed,original,frozen)=="recovery","lost post-migration state")
        with readonly(frozen) as db:
            verify(mode(db,requested="auto")=="recovery" and digest(db)==after,"recovery drift")
        resume_p1(frozen,ready)
        with readonly(ready) as db:
            verify(mode(db,requested="auto")=="p1" and digest(db)==after,"reopen drift")
            integrity(db)
    with readonly(original) as db:
        verify(digest(db)==baseline,"backup changed")
    with readonly(candidate) as db:
        verify(digest(db)==migrated,"candidate changed")
    # Detect concurrent writes without locking the live writer for a full table scan.
    with tempfile.TemporaryDirectory(dir=output) as tmp:
        final = Path(tmp)/"final.db"
        with readonly(source) as live:
            backup(live,final)
        with readonly(final) as db:
            current = mode(db,requested="auto")=="legacy" and digest(db)==baseline
    report = dict(before="legacy",user_version=version,after="p1",schema_version=schema,
                  counts={t:v["rows"] for t,v in before.items() if v},
                  anomalies={t:v["anomalies"] for t,v in before.items() if v},
                  tables_verified=names,reconciliation=result["reconciliation"],
                  integrity=result["integrity"],restart=result.get("restart","not_applicable"),
                  repeat=result["repeat"],before_write=result["rollback"],
                  after_write="recovery",resume_copy="p1",live_matches_snapshot=current)
    (output/"verification.json").write_text(json.dumps(report,indent=2)+"\n")
    verify(current,"source advanced during rehearsal; snapshot retained, do not cut over")
    return report


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source",required=True,type=Path)
    parser.add_argument("--output",required=True,type=Path)
    args = parser.parse_args()
    print(json.dumps(audit(args.source,args.output)))

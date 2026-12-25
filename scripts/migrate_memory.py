"""Offline inventory, restartable migration, and recovery rehearsal on private copies."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import time
from uuid import uuid4

if not __package__:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.memory.switch import mode
from backend.memory.host import exclusive
from backend.memory.billing import release_totals
from backend.memory.audit import LEGACY, PRESERVE, digest, fingerprint, integrity, inventory, reconcile, tables

DDL = Path(__file__).resolve().parents[1] / "backend/memory/migrations/001_core.sql"
JOURNAL = DDL.with_name("rehearsal.sql")


def validate_schema(db, names):
    for table, columns in {"sessions": {"id"}, **LEGACY}.items():
        if table not in names and table != "sessions":
            continue
        info = list(db.execute(f"PRAGMA table_info({table})"))
        if not columns <= {r[1] for r in info} or [r[1] for r in info if r[5]] != ["id"]:
            raise ValueError(f"unsupported legacy schema: {table}")
        if table in LEGACY and db.execute(
                f"SELECT 1 FROM {table} WHERE typeof(id)<>'integer' LIMIT 1").fetchone():
            raise ValueError("expected integer legacy IDs")


def verify_objects(db, sql):
    required = set(re.findall(r"^CREATE (?:TABLE|INDEX|TRIGGER) (\w+)", sql, re.M))
    if required - {r[0] for r in db.execute("SELECT name FROM sqlite_master")}:
        raise ValueError("incomplete migration schema")


def bootstrap(db, names):
    core, journal = DDL.read_text(), JOURNAL.read_text()
    checksum = hashlib.sha256(core.encode()).hexdigest()
    journal_sum = hashlib.sha256(journal.encode()).hexdigest()
    fresh = "schema_migrations" not in names
    frozen = (*PRESERVE, *LEGACY)
    with db:
        if fresh:
            backup_digest = digest(db)
            db.executescript("BEGIN IMMEDIATE;\n" + core + journal)
            source = uuid4().hex
            db.execute("INSERT INTO schema_migrations VALUES (1,?,?,?)",
                       (checksum, time.time_ns() // 1_000_000, source))
        else:
            versions = db.execute("SELECT version,checksum,source_id FROM schema_migrations").fetchall()
            if len(versions) != 1 or tuple(versions[0][:2]) != (1, checksum):
                raise ValueError("unexpected migration version or checksum")
            source = versions[0][2]
            verify_objects(db, core)
            if "migration_snapshot" in names:
                verify_objects(db, journal)
                row = db.execute("""SELECT journal_checksum,state,frozen_digest FROM migration_snapshot
                    WHERE source_id=?""", (source,)).fetchone()
                if not row or row[0] != journal_sum:
                    raise ValueError("unknown migration journal")
                if row[1] == "copying" and digest(db, frozen) != row[2]:
                    raise ValueError("source changed during migration")
                return source, row[1] == "copying"
            # A pre-journal v1 already has decisions. Never backfill missing IDs as new.
            db.executescript("BEGIN IMMEDIATE;\n" + journal)
        db.execute("INSERT INTO migration_snapshot VALUES(?,?,?,'copying',0,NULL,?)",
                   (source, journal_sum, digest(db, frozen), backup_digest if fresh else None))
        if not fresh:
            for table in LEGACY:
                if table in names:
                    for row in db.execute(f"SELECT id,* FROM {table}"):
                        db.execute("INSERT INTO migration_manifest VALUES(?,?,?,?,0,0)",
                                   (source, table, row[0], fingerprint(row[1:]).hex()))
            db.execute("""INSERT INTO migration_manifest SELECT source_id,source_table,legacy_id,NULL,0,1
                FROM legacy_map WHERE status='deleted'""")
            reconcile(db, source)
            db.execute("UPDATE migration_snapshot SET state='ready'")
        return source, fresh


def migrate(db: sqlite3.Connection, *, batch_size=128, after_batch=None) -> dict:
    """Use an exclusive scratch copy. Committed batches resume from their last ID."""
    if db.in_transaction or db.isolation_level is None or batch_size < 1:
        raise ValueError("expected idle transactional connection and positive batch size")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    names = tables(db)
    validate_schema(db, names)
    source, copying = bootstrap(db, names)
    batches = db.execute("SELECT batches FROM migration_snapshot").fetchone()[0]
    if copying:
        for table in LEGACY:
            if table not in names:
                continue
            cursor = db.execute("SELECT max(legacy_id) FROM migration_manifest WHERE source_table=?",
                                (table,)).fetchone()[0]
            while True:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    where = "" if cursor is None else "WHERE id>?"
                    params = (batch_size,) if cursor is None else (cursor, batch_size)
                    rows = db.execute(f"SELECT id,* FROM {table} {where} ORDER BY id LIMIT ?", params)
                    batch = [(source, table, row[0], fingerprint(row[1:]).hex(), batches+1) for row in rows]
                    if not batch:
                        break
                    db.executemany("INSERT INTO migration_manifest VALUES(?,?,?,?,?,0)", batch)
                    db.executemany("INSERT INTO legacy_map VALUES(?,?,?,'quarantined',NULL)",
                                   (x[:3] for x in batch))
                    cursor = batch[-1][2]
                    batches += 1
                    db.execute("UPDATE migration_snapshot SET batches=?", (batches,))
                if after_batch:
                    after_batch(batches)
    with db:
        db.execute("BEGIN IMMEDIATE")
        counts = reconcile(db, source)
        if copying:
            if digest(db, (*PRESERVE, *LEGACY)) != db.execute(
                    "SELECT frozen_digest FROM migration_snapshot").fetchone()[0]:
                raise ValueError("source changed during migration")
            if any(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
                   for table in ("memory_items", "memory_sources", "operation_receipts", "memory_candidates")):
                raise ValueError("unexpected application data during migration")
            db.execute("UPDATE migration_snapshot SET state='ready',baseline=?", (digest(db),))
        rows = {t: c["frozen"]-c["deleted"] if t in names else None for t,c in counts.items()}
        pending = db.execute("SELECT count(*) FROM memory_jobs WHERE kind='delete' AND status='pending'").fetchone()[0]
        if db.execute("SELECT count(*) FROM migration_snapshot").fetchone()[0] != 1:
            raise ValueError("ambiguous migration journal")
        return dict(version=1, source_id=source, created="schema_migrations" not in names, rows=rows,
                    quarantined=sum(c["quarantined"] for c in counts.values()), batches=batches,
                    reconciliation=counts, pending_deletions=pending, integrity="ok")


@contextmanager
def readonly(path):
    uri = path.expanduser().resolve(strict=True).as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def backup(src, target):
    target.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(target)) as dest:
        src.backup(dest)
        dest.execute("PRAGMA journal_mode=DELETE")
        dest.execute("PRAGMA trusted_schema=OFF")
        integrity(dest)


def unused(output):
    # SQLite may attach stale sidecars to a newly published database with the same name.
    for suffix in ("", "-wal", "-shm", "-journal"):
        if os.path.lexists(str(output)+suffix):
            raise FileExistsError(output)


def resume_p1(current, output):
    """Reopen only a verified copy of the most recent recovery state."""
    unused(output)
    with exclusive(current), tempfile.TemporaryDirectory(dir=output.parent) as tmp, readonly(current) as live:
        target = Path(tmp)/"ready.db"
        if mode(live, requested="auto") != "recovery":
            raise ValueError("expected a recovery image")
        backup(live, target)
        with closing(sqlite3.connect(target)) as db:
            report = migrate(db)
            if report["pending_deletions"]:
                raise ValueError("finish pending deletions before release")
            if db.execute("SELECT 1 FROM runs WHERE status='running'").fetchone():
                raise ValueError("reconcile interrupted runs before release")
            report["billing"] = release_totals(db)
            with db:
                db.execute("UPDATE migration_snapshot SET state='ready'")
            if digest(db) != digest(live) or mode(db, requested="auto") != "p1":
                raise ValueError("release verification failed")
            integrity(db)
        os.link(target, output)
        return report


def recover(current, original, output, *, incident=False):
    with exclusive(current):
        return _recover(current,original,output,incident=incident)


def _recover(current, original, output, *, incident=False):
    """Select a verified rollback image. Never overwrite either input or the destination."""
    unused(output)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp, readonly(current) as live:
        row = live.execute("SELECT source_id,state,baseline,backup_digest FROM migration_snapshot").fetchone()
        if mode(live, requested="auto") not in ("p1", "recovery"):
            raise ValueError("cannot recover an incomplete migration")
        verify_objects(live, JOURNAL.read_text())
        verify_objects(live, DDL.read_text())
        if not row or row[1] not in ('ready', 'recovery'):
            raise ValueError("migration not ready")
        versions = live.execute("SELECT version,checksum,source_id FROM schema_migrations").fetchall()
        if versions != [(1, hashlib.sha256(DDL.read_bytes()).hexdigest(), row[0])] or live.execute(
                "SELECT journal_checksum FROM migration_snapshot").fetchone()[0] != hashlib.sha256(JOURNAL.read_bytes()).hexdigest():
            raise ValueError("unknown recovery schema")
        reconcile(live, row[0])
        target = Path(tmp)/"recovered.db"
        if not incident and row[1] == 'ready' and row[2] is not None and digest(live) == row[2]:
            with readonly(original) as old:
                if "schema_migrations" in tables(old) or digest(old) != row[3]:
                    raise ValueError("wrong rollback backup")
                backup(old, target)
            route = "legacy"
        else:
            # Preserve every post-cutover write, including pending deletions, not only legacy IDs.
            backup(live, target)
            with closing(sqlite3.connect(target)) as copy, copy:
                copy.execute("UPDATE migration_snapshot SET state='recovery'")
            route = "recovery"
        with readonly(target) as restored:
            if mode(restored, requested="auto") != route:
                raise ValueError("unexpected restored mode")
            if route == "recovery":
                reconcile(restored, row[0])
                if digest(restored) != digest(live):
                    raise ValueError("recovery mismatch")
            elif digest(restored) != row[3]:
                raise ValueError("backup mismatch")
        os.link(target, output)
        return route


class SimulatedInterruption(Exception):
    pass


def stop_after_first_batch(batch):
    if batch == 1:
        raise SimulatedInterruption


def rehearse(source: Path, output: Path | None = None, *, batch_size=128, drill=False) -> dict:
    if output is not None:
        unused(output)
    with tempfile.TemporaryDirectory(dir=output.parent if output else None) as tmp:
        target = Path(tmp)/"copy.db"
        original = Path(tmp)/"original.db"
        with readonly(source) as src:
            initial_mode = mode(src, requested="auto")
            before = inventory(src)
            preserved = digest(src, PRESERVE)
            backup(src, original if drill else target)
        if drill:
            with readonly(original) as frozen:
                backup(frozen, target)
        interrupted = False
        if drill and initial_mode == "legacy" and any(before[t] and before[t]["rows"] for t in LEGACY):
            with closing(sqlite3.connect(target)) as dest:
                try:
                    migrate(dest, batch_size=batch_size, after_batch=stop_after_first_batch)
                except SimulatedInterruption:
                    interrupted = True
                    if mode(dest, requested="auto") != "off":
                        raise ValueError("incomplete migration became visible")
        with closing(sqlite3.connect(target)) as dest:
            result = migrate(dest, batch_size=batch_size)
            if interrupted:
                result.update(created=True, restart="ok")
            selected = mode(dest, requested="auto")
            if selected not in ("p1", "recovery") or mode(dest, requested="legacy") != "off":
                raise ValueError("unsafe switch")
            result.update(before=initial_mode, after=selected)
            if digest(dest, PRESERVE) != preserved or inventory(dest) != before:
                raise ValueError("legacy data changed during rehearsal")
            result.update(inventory=before, preserved=True)
            if drill:
                first = digest(dest)
                repeat = migrate(dest, batch_size=batch_size)
                if repeat["reconciliation"] != result["reconciliation"] or digest(dest) != first:
                    raise ValueError("non-idempotent migration")
                result["repeat"] = "ok"
        if drill:
            if result["created"]:
                result["rollback"] = recover(target, original, Path(tmp)/"restored.db")
            else:
                with readonly(target) as live:
                    backup(live, Path(tmp)/"restored.db")
                with readonly(Path(tmp)/"restored.db") as restored:
                    reconcile(restored, result["source_id"])
                    if digest(restored) != first:
                        raise ValueError("restored copy differs")
                result["rollback"] = "preserve_p1"
        if output is not None:
            os.link(target, output)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--output", type=Path, help="New private copy. Omit to discard after checks.")
    parser.add_argument("--batch-size", type=int, default=128)
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--inventory-only", action="store_true")
    action.add_argument("--drill", action="store_true")
    action.add_argument("--resume-p1", action="store_true", help="Publish a verified copy after recovery.")
    action.add_argument("--recover-from", type=Path, help="Original pre-cutover backup. Requires --output.")
    args = parser.parse_args()
    if args.inventory_only:
        if args.output:
            parser.error("inventory does not produce a database")
        with readonly(args.source) as db:
            result = inventory(db)
    elif args.resume_p1:
        if not args.output:
            parser.error("release requires a new --output")
        result = resume_p1(args.source,args.output)
    elif args.recover_from:
        if not args.output:
            parser.error("recovery requires a new --output")
        result = {"rollback": recover(args.source, args.recover_from, args.output)}
    else:
        result = rehearse(args.source, args.output, batch_size=args.batch_size, drill=args.drill)
    print(json.dumps(result))

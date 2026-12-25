"""Local console cutover. Never fall back to raw tables in a migrated database."""
from contextlib import closing
import hashlib
import os
import re
from pathlib import Path
import sqlite3


DDL = Path(__file__).with_name("migrations") / "001_core.sql"


def project_id():
    return os.environ.get("ODELE_MEMORY_PROJECT", "").strip() or "local"


def journal_state(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='migration_snapshot'").fetchone():
        return "v1"
    row = db.execute("""SELECT state FROM migration_snapshot JOIN schema_migrations
        USING(source_id) WHERE version=1""").fetchone()
    return row[0] if row else "invalid"


def recovery(db):
    return os.environ.get("ODELE_MEMORY_MODE") == "recovery" or journal_state(db) == "recovery"


def mode(db: sqlite3.Connection, *, requested=None) -> str:
    if requested is None:
        requested = os.environ.get("ODELE_MEMORY_MODE", "auto")
    if requested not in ("auto", "legacy", "p1", "recovery"):
        return "off"
    names = {row[0] for row in db.execute("SELECT name FROM sqlite_master")}
    if not any(name.startswith("memory_") or name in ("schema_migrations", "legacy_map") for name in names):
        return "off" if requested in ("p1","recovery") else "legacy"
    if requested == "legacy":
        return "off"
    sql = DDL.read_bytes()
    required = set(re.findall(r"^CREATE (?:TABLE|INDEX|TRIGGER) (\w+)", sql.decode(), re.M))
    if required - names:
        return "off"
    try:
        state = journal_state(db)
        if state not in ("v1", "ready", "recovery"):
            return "off"
        if state != "v1":
            journal = DDL.with_name("rehearsal.sql").read_bytes()
            if set(re.findall(r"^CREATE (?:TABLE|TRIGGER) (\w+)", journal.decode(), re.M)) - names:
                return "off"
            checksum = db.execute("SELECT journal_checksum FROM migration_snapshot").fetchone()[0]
            if checksum != hashlib.sha256(journal).hexdigest():
                return "off"
        elif "migration_manifest" in names:
            return "off"
        versions = [tuple(row) for row in db.execute("SELECT version,checksum FROM schema_migrations")]
    except sqlite3.DatabaseError:
        return "off"
    if versions != [(1, hashlib.sha256(sql).hexdigest())]:
        return "off"
    return "recovery" if state == "recovery" or requested == "recovery" else "p1"


def require_dispatch(db):
    from .contracts import ConflictError
    if mode(db)!="p1":
        raise ConflictError("task dispatch suspended")


def legacy_enabled(path: Path) -> bool:
    if not path.exists():
        return os.environ.get("ODELE_MEMORY_MODE", "auto") in ("auto", "legacy")
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True)) as db:
        return mode(db) == "legacy"


def active_count(db, project):
    return db.execute("""SELECT count(*) FROM memory_items i JOIN memory_objects o
        ON i.head_revision_id=o.object_id WHERE i.scope_id=? AND o.state='active'""", (project,)).fetchone()[0]

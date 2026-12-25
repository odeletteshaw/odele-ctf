"""Aggregate-only inventory and consistency checks for offline SQLite copies."""
import hashlib
import struct

LEGACY = {"memories": {"id", "content"}, "lessons": {"id", "signal", "action"}}
PRESERVE = ("sessions", "folders", "failed_challenges", "settings")
STATUSES = ("mapped", "quarantined", "rejected", "deleted")


def tables(db):
    return {name for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def inventory(db):
    names = tables(db)
    report = {}
    for table in (*PRESERVE, *LEGACY):
        if table not in names:
            report[table] = None
            continue
        cols = [x[1] for x in db.execute(f"PRAGMA table_info({table})")]
        stats = {"columns": cols, "rows": db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]}
        checks = {}
        for col in LEGACY.get(table, set()) - {"id"}:
            if col in cols:
                checks["empty_"+col] = f"typeof({col})!='text' OR trim({col})=''"
        if table == "lessons":
            if "embedding" in cols:
                checks["missing_embedding"] = "embedding IS NULL OR length(embedding)=0"
            if "count" in cols:
                checks["invalid_count"] = "typeof(count)!='integer' OR count<1"
        if table == "sessions":
            for col in ("state", "spec", "transcript"):
                if col in cols:
                    checks["invalid_"+col] = f"{col} IS NOT NULL AND NOT json_valid({col})"
        stats["anomalies"] = {k: db.execute(f"SELECT count(*) FROM {table} WHERE {v}").fetchone()[0]
                              for k, v in sorted(checks.items())}
        report[table] = stats
    return report


def fingerprint(row):
    # Include the SQLite value type and length, including binary embeddings.
    h = hashlib.sha256()
    for value in row:
        if value is None:
            value = b'n'
        elif isinstance(value, bytes):
            value = b'b' + value
        elif isinstance(value, str):
            value = b's' + value.encode()
        elif isinstance(value, int):
            value = b'i' + struct.pack('>q', value)
        else:
            value = b'f' + struct.pack('>d', value)
        h.update(struct.pack('>Q', len(value)))
        h.update(value)
    return h.digest()


def digest(db, selected=None):
    """Logical data checksum. Stream one row at a time, never include it in reports."""
    h = hashlib.sha256()
    names = tables(db)
    if selected is None:
        for row in db.execute("""SELECT type,name,sql FROM sqlite_master
                WHERE name NOT LIKE 'sqlite_%' ORDER BY type,name"""):
            h.update(fingerprint(row))
    for name in sorted(names if selected is None else names.intersection(selected)):
        if name.startswith('sqlite_') or name == 'migration_snapshot':
            continue
        quoted = '"' + name.replace('"', '""') + '"'
        info = list(db.execute(f"PRAGMA table_info({quoted})"))
        h.update(fingerprint((name, *(x[1] for x in info))))
        keys = sorted((x[5], x[0]+1) for x in info if x[5])
        order = ','.join(str(i) for _, i in keys) or 'rowid'
        for row in db.execute(f"SELECT * FROM {quoted} ORDER BY {order}"):
            h.update(fingerprint(row))
    return h.hexdigest()


def integrity(db):
    if db.execute("PRAGMA foreign_key_check").fetchone() or [
            x[0] for x in db.execute("PRAGMA integrity_check")] != ['ok']:
        raise ValueError("database integrity check failed")


def reconcile(db, source):
    """Check membership both ways, including IDs no longer present in legacy tables."""
    for table in ("legacy_map", "migration_manifest"):
        if db.execute(f"SELECT 1 FROM {table} WHERE source_id<>? LIMIT 1", (source,)).fetchone():
            raise ValueError("unexpected migration source")
    if db.execute("""SELECT 1 FROM legacy_map m LEFT JOIN migration_manifest f
            USING(source_id,source_table,legacy_id) WHERE f.legacy_id IS NULL LIMIT 1""").fetchone():
        raise ValueError("unexpected legacy mapping")
    if db.execute("""SELECT 1 FROM legacy_map m WHERE
            (status IN ('deleted','rejected') AND target_ref IS NOT NULL) OR
            (status='quarantined' AND target_ref IS NOT NULL AND NOT EXISTS
                (SELECT 1 FROM memory_candidates c WHERE c.candidate_id=m.target_ref AND c.status='pending')) OR
            (status='mapped' AND NOT EXISTS (
                SELECT 1 FROM memory_items i JOIN memory_objects o ON o.object_id=i.head_revision_id
                JOIN memory_revisions v ON i.item_id=v.item_id
                JOIN consolidation_decisions d ON d.target_id=v.revision_id
                WHERE i.item_id=m.target_ref AND o.state<>'deleted' AND d.action='approved'
                AND (m.source_table<>'lessons' OR i.kind='lesson'))) LIMIT 1""").fetchone():
        raise ValueError("dangling or unapproved mapping")
    if db.execute("""SELECT 1 FROM memory_jobs j LEFT JOIN memory_objects o
            ON j.source_revision=o.object_id WHERE j.kind='delete' AND
            (o.object_id IS NULL OR (j.status='done' AND o.state<>'deleted')
            OR (j.status='pending' AND o.state<>'deleting')) LIMIT 1""").fetchone():
        raise ValueError("inconsistent deletion job")
    if db.execute("""SELECT 1 FROM memory_revisions v JOIN memory_objects o ON o.object_id=v.revision_id
            WHERE o.state='deleted' AND (v.body<>'' OR v.conditions_json<>'{}' OR EXISTS
            (SELECT 1 FROM memory_sources s WHERE s.revision_id=v.revision_id)) LIMIT 1""").fetchone():
        raise ValueError("deleted revision still contains data")
    report = {}
    names = tables(db)
    for table in LEGACY:
        counts = dict.fromkeys(STATUSES, 0)
        frozen = db.execute("""SELECT f.legacy_id,f.row_digest,f.deleted,m.status
            FROM migration_manifest f LEFT JOIN legacy_map m USING(source_id,source_table,legacy_id)
            WHERE f.source_table=? ORDER BY f.legacy_id""", (table,))
        actual = iter(db.execute(f"SELECT id,* FROM {table} ORDER BY id")) if table in names else iter(())
        for key, expected, deleted, status in frozen:
            if status not in counts or bool(deleted) != (status == "deleted"):
                raise ValueError(f"missing mapping or deletion marker: {table}")
            counts[status] += 1
            if not deleted:
                row = next(actual, None)
                if row is None or row[0] != key or fingerprint(row[1:]).hex() != expected:
                    raise ValueError(f"legacy ID or content drift: {table}")
        if next(actual, None) is not None:
            raise ValueError(f"unexpected or resurrected legacy row: {table}")
        report[table] = dict(frozen=sum(counts.values()), **counts)
    integrity(db)
    return report

def verify_legacy_row(db, table, key):
    """A reused numeric ID must never authorize deletion or approval of different data."""
    if table not in LEGACY:
        raise ValueError("unknown legacy table")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='migration_manifest'").fetchone():
        return  # Pre-journal v1.
    expected = db.execute("""SELECT row_digest FROM migration_manifest
        WHERE source_table=? AND legacy_id=? AND deleted=0""", (table,key)).fetchone()
    actual = db.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
    if not expected or not actual or fingerprint(actual).hex() != expected[0]:
        from .contracts import ConflictError
        raise ConflictError("legacy source changed")

"""Project-scoped management views. Never read old lesson text after cutover."""
from dataclasses import asdict
import json

from . import disputes
from .contracts import ConflictError
from .database import now_ms
from .lineage import roots
from .longterm import _claim, _source
from .repositories.base import encode

HEADS = """SELECT i.item_id,i.kind,i.logical_key,i.lock_version,v.revision_no,
    v.revision_id,v.recorded_ms,v.review_due_ms,v.valid_until_ms,o.state,
    CASE WHEN o.state IN ('active','suspended') THEN v.body END body,
    CASE WHEN o.state IN ('active','suspended') THEN v.conditions_json END conditions_json
    FROM memory_items i JOIN memory_revisions v ON v.revision_id=i.head_revision_id
    JOIN memory_objects o ON o.object_id=v.revision_id
    WHERE i.scope_id=? AND o.state NOT IN ('deleted','deleting')"""


def items(r, kind, state, source, q, limit, offset):
    sql = HEADS
    params = [r.items.scope]
    for column, value in [('i.kind', kind), ('o.state', state)]:
        if value:
            sql += f" AND {column}=?"
            params.append(value)
    if source:
        sql += """ AND EXISTS(SELECT 1 FROM memory_sources s WHERE s.revision_id=v.revision_id
                  AND s.source_object_id=?)"""
        params.append(source)
    if q:
        sql += """ AND (instr(lower(i.logical_key),lower(?)) OR
            (o.state IN ('active','suspended') AND instr(lower(v.body),lower(?))))"""
        params.extend([q, q])
    db = r.items.db
    total = db.execute(f"SELECT count(*) FROM ({sql})", params).fetchone()[0]
    rows = db.execute(sql + " ORDER BY v.recorded_ms DESC,i.item_id LIMIT ? OFFSET ?", [*params, limit, offset])
    return dict(total=total, items=[dict(row) for row in rows])


def evidence(db, revision):
    rows = db.execute("""SELECT s.source_object_id,s.stance,s.verification,s.verified_ms,s.reviewer,
        o.state,o.object_kind,o.source_ref FROM memory_sources s JOIN memory_objects o
        ON o.object_id=s.source_object_id WHERE s.revision_id=? ORDER BY s.source_object_id""", (revision,))
    for row in rows:
        data = dict(row)
        raw = data.pop("source_ref")
        if raw and raw.startswith('{"claim":') and row["object_kind"] == "declaration":
            meta = json.loads(raw)
            data.update(source_digest=meta.get("source"),group_digest=meta.get("group"),
                        origin="product" if "origin" in meta else "owner",run_id=meta.get("run"))
        yield data


def detail(r, item):
    db = r.items.db
    head = db.execute(HEADS + " AND i.item_id=?", (r.items.scope, item)).fetchone()
    if not head:
        raise KeyError(item)
    versions = db.execute("""SELECT v.revision_id,v.revision_no,v.recorded_ms,v.valid_from_ms,
        v.valid_until_ms,v.review_due_ms,o.state,v.body,v.conditions_json
        FROM memory_revisions v JOIN memory_objects o ON v.revision_id=o.object_id
        WHERE v.item_id=? AND v.scope_id=? ORDER BY v.revision_no DESC""", (item, r.items.scope))
    history = []
    for row in versions:
        version = dict(row)
        if head["body"] is None or row["state"] not in ("active","superseded","suspended"):
            version.update(body=None, conditions_json=None)
        version["evidence"] = list(evidence(db, row["revision_id"]))
        history.append(version)
    ids = db.execute("""SELECT legacy_id FROM legacy_map WHERE status='mapped'
        AND source_table='lessons' AND target_ref=? ORDER BY legacy_id""", (item,))
    return dict(head, revisions=history, legacy_ids=[row[0] for row in ids])


def candidates(r):
    db = r.items.db
    grouped = disputes.groups(r)
    decisions = {k:disputes.inspect_group(r,v) for k,v in grouped.items()}
    rows = db.execute("""SELECT candidate_id FROM memory_candidates
        WHERE scope_id=? AND status='pending' ORDER BY rowid""", (r.items.scope,))
    for row in rows:
        c = r.candidates.get(row[0])
        p = c.proposal
        if db.execute("""SELECT 1 FROM memory_items i JOIN memory_objects o ON o.object_id=i.head_revision_id
            WHERE i.scope_id=? AND i.logical_key=? AND o.state='deleting'""", (r.items.scope,p.logical_key)).fetchone():
            continue
        match = db.execute(HEADS + " AND i.kind=? AND i.logical_key=? AND v.conditions_json=?",
                           (r.items.scope,p.kind,p.logical_key,encode(json.loads(p.conditions_json)))).fetchone()
        ids = db.execute("""SELECT legacy_id FROM legacy_map WHERE status='quarantined'
            AND source_table='lessons' AND target_ref=?""", (c.candidate_id,))
        groups = set()
        origins = []
        for ref in p.source_refs:
            source = r.evidence.require_object(ref)
            meta = json.loads(source["source_ref"] or "{}") if source["object_kind"]=="declaration" else {}
            state = source["state"]
            try:
                groups.add(_source(r,ref,_claim(p),"support"))
            except (ConflictError,KeyError,TypeError,ValueError):
                if state=="active":
                    state = "unverifiable"
            origins.append(dict(id=ref,kind="product" if "origin" in meta else "owner",
                                state=state,run_id=meta.get("run")))
        yield dict(asdict(c),dispute=decisions[disputes.variant(p)],target=dict(match) if match else None,legacy_ids=[x[0] for x in ids],
                   origins=origins,independent_groups=len(groups))


def compatible(db, project, lesson_id=None):
    # Reject duplicate numeric IDs even when the second mapping belongs to another scope.
    sql = """SELECT m.legacy_id id,i.logical_key signal,v.body action,v.revision_id,i.item_id,i.lock_version,
        'lesson' category,'' pitfall,0 success,1 count,v.recorded_ms/1000.0 last_seen,
        v.recorded_ms/1000.0 created_at FROM legacy_map m
        JOIN memory_items i ON m.target_ref=i.item_id
        JOIN memory_revisions v ON v.revision_id=i.head_revision_id
        JOIN memory_objects o ON o.object_id=v.revision_id
        WHERE i.scope_id=? AND i.kind='lesson' AND m.source_table='lessons' AND m.status='mapped'
        AND m.source_id=(SELECT source_id FROM schema_migrations)
        AND (SELECT count(*) FROM legacy_map x WHERE x.source_table='lessons' AND x.legacy_id=m.legacy_id)=1"""
    if lesson_id is not None:
        return db.execute(sql+" AND m.legacy_id=?", (project, lesson_id)).fetchone()
    now = now_ms()
    rows = db.execute(sql+""" AND o.state='active' AND v.valid_from_ms<=?
        AND (v.valid_until_ms IS NULL OR v.valid_until_ms>?) AND (v.review_due_ms IS NULL OR v.review_due_ms>?)
        AND NOT EXISTS(SELECT 1 FROM memory_conflicts c WHERE c.state='open'
            AND (c.left_id=v.revision_id OR c.right_id=v.revision_id))
        AND EXISTS(SELECT 1 FROM memory_sources s JOIN memory_objects src ON src.object_id=s.source_object_id
            WHERE s.revision_id=v.revision_id AND s.verification='verified' AND s.stance='support'
            AND src.state='active') ORDER BY last_seen DESC,m.legacy_id""", (project,now,now,now))
    result = []
    for x in rows:
        try:
            roots(db,(x["revision_id"],))
        except ConflictError:
            continue
        result.append(dict(id=x["id"], signal=x["signal"], action=x["action"], category=x["category"],
                           pitfall=x["pitfall"], success=bool(x["success"]), count=x["count"],
                           last_seen=x["last_seen"], created_at=x["created_at"]))
    return result


def impact(r, item):
    # Count run copies too, without disclosing their identifiers or contents.
    db = r.items.db
    head = db.execute(HEADS + " AND i.item_id=?", (r.items.scope, item)).fetchone()
    if not head:
        raise KeyError(item)
    revisions = [row[0] for row in db.execute(
        "SELECT revision_id FROM memory_revisions WHERE item_id=?", (item,))]
    affected = {oid for revision in revisions for oid, _ in r.dependencies.downstream(revision)}
    ids = db.execute("""SELECT legacy_id FROM legacy_map WHERE target_ref=?
        AND source_table='lessons' AND status='mapped' ORDER BY legacy_id""", (item,))
    return dict(dependent_count=len(affected), legacy_ids=[row[0] for row in ids],
                lock_version=head["lock_version"], versions=len(revisions))

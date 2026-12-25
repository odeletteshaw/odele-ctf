"""Erase stored memory content and direct copies while preserving opaque audit IDs."""
import json

from .audit import verify_legacy_row
from .repositories.items import Items


def purge(r, item: str) -> None:
    db = r.items.db
    roots = dict(db.execute("SELECT revision_id,scope_id FROM memory_revisions WHERE item_id=?", (item,)))
    targets = roots.copy()
    for rid in roots:
        targets.update(r.dependencies.downstream(rid, copies_only=True))

    # Freeze the closure before removing edges. Requires-only consumers stay suspended.
    for oid, scope in targets.items():
        repo = Items(db, scope, r.items.operation)
        obj = repo.require_object(oid)
        if obj["state"] == "deleted":
            continue
        if obj["state"] == "deleting" and oid not in roots:
            # Another job owns that item's head and all of its versions.
            continue
        repo._invalidate_dependents(oid)
        head = db.execute("""SELECT i.item_id,i.kind,i.logical_key,i.head_revision_id,v.conditions_json
            FROM memory_revisions v JOIN memory_items i ON i.item_id=v.item_id
            WHERE v.revision_id=?""", (oid,)).fetchone()
        if head:
            db.execute("""UPDATE memory_conflicts SET overlap_json='{}',state='resolved',resolution_ref=?
                WHERE left_id=? OR right_id=?""", (r.items.operation, oid, oid))
            sources = list(db.execute("SELECT source_object_id FROM memory_sources WHERE revision_id=?", (oid,)))
            db.execute("DELETE FROM memory_sources WHERE revision_id=?", (oid,))
            for (source,) in sources:
                # A verified declaration is scoped to one claim. Preserve shared origins.
                db.execute("""UPDATE memory_objects SET state='deleted',source_ref=NULL
                    WHERE object_id=? AND object_kind='declaration' AND source_ref LIKE '{"claim":%'
                    AND NOT EXISTS(SELECT 1 FROM memory_sources WHERE source_object_id=?)""", (source, source))
                db.execute("""DELETE FROM context_dependencies WHERE consumer_id=? AND EXISTS
                    (SELECT 1 FROM memory_objects WHERE object_id=? AND state='deleted')""",(source,source))
            db.execute("UPDATE memory_revisions SET body='',conditions_json='{}' WHERE revision_id=?", (oid,))
            if head["head_revision_id"] == oid:
                for table in ("lessons", "memories"):
                    ids = db.execute("""SELECT legacy_id,source_id FROM legacy_map WHERE target_ref=?
                        AND source_table=? AND status='mapped'""", (head["item_id"],table)).fetchall()
                    for legacy_id, source_id in ids:
                        if source_id != db.execute("SELECT source_id FROM schema_migrations").fetchone()[0]:
                            raise ValueError("legacy origin unavailable")
                        if db.execute("SELECT count(*) FROM legacy_map WHERE source_table=? AND legacy_id=?",
                                      (table,legacy_id)).fetchone()[0] != 1:
                            raise ValueError("ambiguous legacy ID")
                        verify_legacy_row(db, table, legacy_id)
                        db.execute(f"DELETE FROM {table} WHERE id=?", (legacy_id,))
                    db.execute("""UPDATE legacy_map SET status='deleted',target_ref=NULL
                        WHERE target_ref=? AND source_table=? AND status='mapped'""", (head["item_id"],table))
                db.execute("""UPDATE memory_items SET logical_key='deleted:'||item_id,variant_key='',
                    lock_version=lock_version+1 WHERE item_id=?""", (head["item_id"],))
            _erase_candidates(db, scope, oid, head)
        db.execute("UPDATE memory_objects SET source_ref=NULL WHERE object_id=?", (oid,))
        event = db.execute("SELECT kind,sanitized_json FROM memory_events WHERE object_id=?", (oid,)).fetchone()
        if event:
            # Retain only the opaque step key for checkpoint invalidation.
            key = json.loads(event["sanitized_json"]).get("key")
            db.execute("UPDATE memory_events SET sanitized_json=? WHERE object_id=?",
                       (json.dumps({"key": key}) if key else "{}", oid))
        db.execute("""UPDATE memory_jobs SET status='cancelled' WHERE kind<>'delete'
            AND status IN ('pending','running') AND (source_ref=? OR source_revision=?)""", (oid, oid))
        repo._transition(oid, obj["state"], "deleted", "cleanup")
    # An unpurged consumer must still see that its required provider is gone.
    for oid in targets:
        db.execute("""DELETE FROM context_dependencies WHERE consumer_id=? AND EXISTS
            (SELECT 1 FROM memory_objects WHERE object_id=? AND state='deleted')""", (oid, oid))


def _erase_candidates(db, scope, rid, head):
    rows = db.execute("""SELECT candidate_id,draft_json,status FROM memory_candidates
        WHERE scope_id=? AND draft_json<>'{}'""", (scope,)).fetchall()
    for row in rows:
        draft = json.loads(row["draft_json"])
        linked = db.execute("""SELECT 1 FROM consolidation_decisions WHERE candidate_id=? AND target_id=?""",
                            (row["candidate_id"], rid)).fetchone()
        same_variant = (draft.get("kind") == head["kind"] and draft.get("logical_key") == head["logical_key"]
                        and draft.get("conditions_json") == head["conditions_json"])
        if linked or (same_variant and head["head_revision_id"] == rid):
            db.execute("UPDATE legacy_map SET target_ref=NULL WHERE target_ref=? AND status='quarantined'",
                       (row["candidate_id"],))
            db.execute("""UPDATE memory_candidates SET draft_json='{}',source_refs_json='{}',
                status='rejected',lock_version=lock_version+1 WHERE candidate_id=?""", (row["candidate_id"],))

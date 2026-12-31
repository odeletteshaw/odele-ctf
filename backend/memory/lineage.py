"""Validity of committed artifacts and their transitive memory inputs."""
import hashlib
import json
import unicodedata

from .contracts import ConflictError
from .database import now_ms


def roots(db, objects):
    """Collect exact versions. Expiration does not necessarily advance an epoch."""
    if not objects:
        return set()
    stamp = now_ms()
    rows = db.execute("""WITH RECURSIVE upstream(id) AS (
        SELECT value FROM json_each(?) UNION
        SELECT d.provider_id FROM context_dependencies d JOIN upstream u ON d.consumer_id=u.id
    ) SELECT u.id,o.state,o.object_kind,v.valid_from_ms,v.review_due_ms,v.valid_until_ms,
        i.head_revision_id,EXISTS(SELECT 1 FROM memory_conflicts c WHERE c.state='open'
        AND (c.left_id=u.id OR c.right_id=u.id))
        FROM upstream u LEFT JOIN memory_objects o ON o.object_id=u.id
        LEFT JOIN memory_revisions v ON v.revision_id=u.id
        LEFT JOIN memory_items i ON i.item_id=v.item_id""",(json.dumps(sorted(objects)),)).fetchall()
    versions = set()
    for oid,state,kind,start,due,end,head,conflict in rows:
        if state!="active":
            raise ConflictError("inactive input")
        if kind=="revision":
            if (head!=oid or conflict or start>stamp or any(t is not None and t<=stamp for t in (due,end))):
                raise ConflictError("stale input")
            versions.add(oid)
    if versions:
        _check_evidence(db,versions)
    return versions


def _check_evidence(db,versions):
    # The recursive query already followed product edges. Verify their commitments
    # once, without recursively traversing each prefix again.
    from .formation import products_valid
    rows = db.execute("""SELECT v.revision_id,i.scope_id,i.kind,i.logical_key,v.body,v.conditions_json
        FROM memory_revisions v JOIN memory_items i USING(item_id)
        WHERE v.revision_id IN (SELECT value FROM json_each(?)) AND i.kind IN ('fact','lesson')""",
        (json.dumps(sorted(versions)),)).fetchall()
    for rid,scope,kind,key,body,conditions in rows:
        sources = db.execute("""SELECT s.*,o.source_ref FROM memory_sources s
            JOIN memory_objects o ON o.object_id=s.source_object_id
            WHERE s.revision_id=? AND o.scope_id=? AND o.state='active' AND s.verification='verified'""",
            (rid,scope)).fetchall()
        if (not sources or any(e["stance"]!="support" for e in sources)
                or not products_valid(db,scope,sources,kind,key,body,json.loads(conditions),check_lineage=False)):
            raise ConflictError("unverified dependency")


def history_versions(db,project,history,attempt):
    """A history handle names a host confirmation, never arbitrary transcript text."""
    for oid in history:
        if not db.execute("""SELECT 1 FROM memory_events e JOIN runs r USING(run_id)
            WHERE e.object_id=? AND e.actor='host' AND e.kind='confirm' AND e.publish_seq IS NOT NULL
            AND r.project_id=? AND (r.status='completed' OR
                (r.status='running' AND EXISTS(SELECT 1 FROM node_attempts n
                    WHERE n.run_id=r.run_id AND n.attempt_id=?)))""",(oid,project,attempt)).fetchone():
            raise ConflictError("history unavailable")
    return roots(db,history)


def attempt_inputs(db,run,attempt):
    inputs = {row[0] for row in db.execute("""SELECT DISTINCT revision_id FROM memory_reads
        WHERE run_id=? AND attempt_id=? AND stage IN ('validated','sent')""",(run,attempt))}
    inputs.update(row[0] for row in db.execute("""SELECT object_id FROM memory_objects
        WHERE scope_id=? AND object_kind='artifact' AND source_ref=?""",(run,"attempt:"+attempt)))
    roots(db,inputs)
    return inputs


def link_event(db,run,event,providers):
    if not providers:
        return
    roots(db,providers)
    oid = db.execute("SELECT object_id FROM memory_events WHERE run_id=? AND event_id=?",
                     (run,event)).fetchone()[0]
    db.executemany("INSERT OR IGNORE INTO context_dependencies VALUES(?,?,'derived_from')",
                   [(oid,p) for p in sorted(providers)])


def link_confirmation(run,event,key,step,proposal=None):
    db = run.db
    confirmations = run.confirmations(run.checkpoint().through_seq) if step.depends_on else {}
    inputs = {confirmations[k][0] for k in step.depends_on}
    if proposal is not None:
        inputs.add(db.execute("SELECT object_id FROM memory_events WHERE run_id=? AND event_id=?",
                              (run.scope,proposal)).fetchone()[0])
    attempt = db.execute("""SELECT attempt_id,status FROM node_attempts
        WHERE run_id=? AND node_id=? ORDER BY rowid DESC LIMIT 1""",(run.scope,key)).fetchone()
    if attempt is None:
        # Team waves key their fixed steps by role *kind* (e.g. "harvest"/"expert") while
        # storing the role *id* in node_attempts.node_id (e.g. "knowledge-harvester"/
        # "expert-web"). Fall back to matching the role column so a kind step still links
        # to its node attempt instead of raising "missing node attribution".
        attempt = db.execute("""SELECT attempt_id,status FROM node_attempts
            WHERE run_id=? AND role=? ORDER BY rowid DESC LIMIT 1""",(run.scope,key)).fetchone()
    if attempt:
        if attempt[1]!="completed":
            raise ConflictError("node result unavailable")
        inputs.update(attempt_inputs(db,run.scope,attempt[0]))
    elif not proposal and not inputs and db.execute("""SELECT 1 FROM memory_reads
            WHERE run_id=? AND stage IN ('validated','sent')""",(run.scope,)).fetchone():
        raise ConflictError("missing node attribution")
    link_event(db,run.scope,event,inputs)
    return attempt[0] if attempt else None

def output_ref(text):
    normalized = " ".join(unicodedata.normalize("NFKC",text).casefold().split())
    return "output:"+hashlib.sha256(normalized.encode()).hexdigest()


def check_output(db,project,prompt,versions):
    """Catch accidental replay even if a previous response is labelled as new input."""
    refs = {output_ref(prompt)}
    refs.update(output_ref(line) for line in prompt.splitlines() if line.strip())
    matches = [row[0] for row in db.execute("""SELECT o.object_id FROM memory_objects o
        JOIN runs r ON r.run_id=o.scope_id WHERE r.project_id=? AND o.object_kind='summary'
        AND o.source_ref IN (SELECT value FROM json_each(?))""",(project,json.dumps(sorted(refs))))]
    if matches and not roots(db,matches).issubset(versions):
        raise ConflictError("missing history for model output")

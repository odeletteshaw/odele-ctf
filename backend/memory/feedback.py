"""Owner feedback stays bound to the original read. Never promote signals to evidence."""
from uuid import uuid4

from . import calls
from .contracts import State
from .database import now_ms


def record_owner(r, data):
    db, project = r.items.db, r.items.scope
    run = data.run_id
    if not db.execute("SELECT 1 FROM runs WHERE run_id=? AND project_id=?", (run, project)).fetchone():
        raise KeyError(run)
    if data.target_kind == "run":
        if data.target_id != run:
            raise KeyError(data.target_id)
    elif data.target_kind == "request":
        if not db.execute("SELECT 1 FROM memory_reads WHERE run_id=? AND request_id=?",
                          (run, data.target_id)).fetchone() and not (
                calls.installed(db) and db.execute("SELECT 1 FROM memory_calls WHERE run_id=? AND request_id=?",
                                                   (run,data.target_id)).fetchone()):
            raise KeyError(data.target_id)
    else:
        if calls.installed(db) and db.execute("""SELECT 1 FROM memory_calls c JOIN memory_reads x
                ON x.request_id=c.request_id WHERE x.read_id=? AND x.stage!='sent'""",(data.target_id,)).fetchone():
            raise KeyError(data.target_id)
        row = db.execute("""SELECT i.item_id,i.lock_version,i.head_revision_id,x.revision_id,
                o.state,h.state AS head_state
            FROM memory_reads x JOIN memory_revisions v ON v.revision_id=x.revision_id
            JOIN memory_items i ON i.item_id=v.item_id JOIN memory_objects o ON o.object_id=x.revision_id
            JOIN memory_objects h ON h.object_id=i.head_revision_id
            WHERE x.run_id=? AND x.read_id=? AND i.scope_id=?""", (run,data.target_id,project)).fetchone()
        if not row or row["head_state"] in ("deleted","deleting") or row["state"] == "deleted":
            raise KeyError(data.target_id)
        # A request-level complaint cannot identify which of several claims was wrong.
        if (data.kind == "incorrect" and row["state"] == "active"
                and row["revision_id"] == row["head_revision_id"]):
            r.items.block(row["item_id"], row["lock_version"], State.SUSPENDED, "owner_feedback")
    fid = uuid4().hex
    db.execute("INSERT INTO memory_feedback VALUES(?,?,?,?,?,?,?,?,?)",
               (fid,run,data.target_kind,data.target_id,data.kind,"owner",None,r.items.operation,now_ms()))
    return fid


def summary(r, offset=0, limit=30):
    db, project = r.items.db, r.items.scope
    # Group by the immutable read_id. A request label must not mark every card as helpful.
    base = """ FROM memory_reads x JOIN runs t ON t.run_id=x.run_id
        JOIN memory_revisions v ON v.revision_id=x.revision_id
        JOIN memory_items i ON i.item_id=v.item_id
        JOIN memory_objects h ON h.object_id=i.head_revision_id
        JOIN memory_objects o ON o.object_id=v.revision_id
        WHERE t.project_id=? AND i.scope_id=? AND h.state NOT IN ('deleted','deleting')
        AND o.state<>'deleted'"""
    params = (project,project)
    labeled = """EXISTS(SELECT 1 FROM memory_feedback f WHERE f.target_kind='read'
        AND f.run_id=x.run_id AND f.target_id=x.read_id AND f.actor='owner')"""
    coverage = {}
    for stage,total,rated in db.execute(f"SELECT x.stage,count(*),sum({labeled})"+base+" GROUP BY x.stage",params):
        coverage[stage] = dict(total=total, rated=rated, unrated=total-rated, coverage=rated/total)
    signals = db.execute("""SELECT CASE WHEN f.actor='owner' THEN 'owner' ELSE 'agent' END actor_type,
        f.target_kind,f.kind,count(*) n FROM memory_feedback f JOIN runs t ON t.run_id=f.run_id
        WHERE t.project_id=? GROUP BY actor_type,f.target_kind,f.kind ORDER BY 1,2,3""", (project,))
    reads = db.execute("""SELECT x.run_id,x.read_id,x.stage,x.request_id,x.revision_id,x.token_cost,x.attempt_id,
        i.item_id,i.logical_key,v.revision_no,o.state,
        (SELECT f.kind FROM memory_feedback f WHERE f.target_kind='read' AND f.actor='owner'
            AND f.run_id=x.run_id AND f.target_id=x.read_id ORDER BY f.rowid DESC LIMIT 1) rating"""
        +base+" ORDER BY x.rowid DESC LIMIT ? OFFSET ?", (*params,limit,offset))
    records = [dict(x) for x in reads]
    tracked = calls.installed(db)
    for row in records:
        row["can_rate"] = row["stage"]=="sent" or not tracked or not db.execute(
            "SELECT 1 FROM memory_calls WHERE request_id=?",(row["request_id"],)).fetchone()
    return dict(**calls.report(db,project,offset,limit),coverage=coverage, signals=[dict(x) for x in signals],
                reads=records, total=sum(s["total"] for s in coverage.values()))


def record_delivery(store, project, req, run_id, request_id, token_costs: dict[str, int]):
    """Trusted host callback after dispatch. Keys are the exact validated revision IDs."""
    from .contracts import ConflictError

    if not token_costs or any(type(n) is not int or n < 0 for n in token_costs.values()):
        raise ValueError("expected per-version token accounting")

    def save(r):
        db = r.items.db
        if calls.installed(db) and db.execute("SELECT 1 FROM memory_calls WHERE request_id=?",(request_id,)).fetchone():
            raise ConflictError("requires transport acknowledgment")
        rows = db.execute("""SELECT x.attempt_id,x.revision_id FROM memory_reads x
            JOIN runs t ON x.run_id=t.run_id JOIN memory_objects o ON o.object_id=x.revision_id
            WHERE t.project_id=? AND x.run_id=? AND x.request_id=? AND x.stage='validated'
            AND o.state NOT IN ('deleted','deleting')""", (project,run_id,request_id)).fetchall()
        if {x[1] for x in rows} != set(token_costs) or len({x[0] for x in rows}) != 1:
            raise ConflictError("request or version mismatch")
        if db.execute("SELECT 1 FROM memory_reads WHERE request_id=? AND stage='sent'",(request_id,)).fetchone():
            raise ConflictError("dispatch already recorded")
        for attempt,rid in rows:
            db.execute("INSERT INTO memory_reads VALUES(?,?,?,?,?,'sent','host',?)",
                       (uuid4().hex,run_id,attempt,request_id,rid,token_costs[rid]))
        return None

    store.write(project,req,"record_delivery",
                dict(run=run_id,request=request_id,costs=token_costs),save)

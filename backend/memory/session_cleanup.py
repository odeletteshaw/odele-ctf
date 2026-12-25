"""Remove closed session-local records in the caller's SQLite transaction."""
from . import billing
from .calls import installed
from .contracts import ConflictError
from .repositories.base import encode
from .switch import mode


def closed_runs(db, project, session_id):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone():
        return []
    rows = db.execute("SELECT run_id,project_id,status FROM runs WHERE session_id=?",(session_id,)).fetchall()
    if rows and (mode(db)!="p1" or any(p!=project or status=="running" for _,p,status in rows)):
        raise ConflictError("session has active or inaccessible runs")
    return [r[0] for r in rows]


def erase(db, project, session_id):
    ids = closed_runs(db,project,session_id)
    if ids:
        # Resume chains reference checkpoints; defer constraints until all children are gone.
        db.execute("PRAGMA defer_foreign_keys=ON")
        runs = "IN (SELECT value FROM json_each(?))"
        args = (encode(ids),)
        objects = f"IN (SELECT object_id FROM memory_objects WHERE scope_id {runs})"
        if (db.execute(f"SELECT 1 FROM memory_sources WHERE source_object_id {objects}",args).fetchone()
                or db.execute(f"""SELECT 1 FROM context_dependencies WHERE provider_id {objects}
                                  AND consumer_id NOT {objects}""",args+args).fetchone()):
            raise ConflictError("review dependent evidence before deleting this session")
        # Deleting just one side must not release a disputed draft in another session.
        if db.execute(f"""SELECT 1 FROM memory_candidates a JOIN memory_candidates b
                ON a.scope_id=b.scope_id AND a.status='pending' AND b.status='pending'
                AND json_extract(a.draft_json,'$.kind','$.logical_key','$.conditions_json')
                  = json_extract(b.draft_json,'$.kind','$.logical_key','$.conditions_json')
                WHERE a.run_id {runs} AND (b.run_id IS NULL OR b.run_id NOT {runs})
                AND (json_extract(a.draft_json,'$.claim')<>json_extract(b.draft_json,'$.claim')
                  OR json_array_length(a.source_refs_json,'$.counter_refs')>0)""",args+args).fetchone():
            raise ConflictError("review disputed evidence before deleting its source")
        db.execute(f"DELETE FROM context_dependencies WHERE consumer_id {objects}",args)
        db.execute(f"DELETE FROM memory_transitions WHERE object_id {objects}",args)
        db.execute(f"""UPDATE memory_candidates SET draft_json='{{}}',source_refs_json='{{}}',
            run_id=NULL,archive_revision=NULL,status='rejected',lock_version=lock_version+1
            WHERE run_id {runs}""",args)
        db.execute(f"""DELETE FROM memory_jobs WHERE source_ref {runs} OR source_revision {runs}
            OR source_ref {objects} OR source_revision {objects}""",args*4)
        if installed(db):
            billing.detach(db,project,db.execute(f"SELECT request_id FROM memory_calls WHERE run_id {runs}",args))
            db.execute(f"DELETE FROM memory_calls WHERE run_id {runs}",args)
        for table in ("memory_feedback","memory_reads","run_transcripts","checkpoints",
                      "memory_events","node_attempts","runs"):
            db.execute(f"DELETE FROM {table} WHERE run_id {runs}",args)
        db.execute(f"DELETE FROM memory_objects WHERE scope_id {runs}",args)
        # Preserve opaque operation identities so a delayed retry cannot recreate deleted state.
        db.execute(f"""UPDATE operation_receipts SET scope_id=?,status='deleted',result_ref=NULL
                       WHERE scope_id {runs} OR (scope_id=? AND result_ref {runs})""",
                   (project,*args,project,*args))
        db.execute(f"DELETE FROM memory_scopes WHERE scope_id {runs}",args)
    db.execute("DELETE FROM sessions WHERE id=?",(session_id,))

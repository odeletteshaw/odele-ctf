from uuid import uuid4

from ..contracts import ConflictError, Entry, Item, State
from ..database import now_ms
from .base import Repository, encode
from .dependencies import Dependencies


class Items(Repository):
    def get(self, item_id: str) -> Item:
        row = self.db.execute("""SELECT i.*,r.body,r.conditions_json,o.state FROM memory_items i
            JOIN memory_revisions r ON r.revision_id=i.head_revision_id
            JOIN memory_objects o ON o.object_id=r.revision_id
            WHERE i.scope_id=? AND i.item_id=?""", (self.scope, item_id)).fetchone()
        if not row:
            raise KeyError("unknown scoped item")
        state = State(row["state"])
        head = None
        if state == State.ACTIVE:
            rid = row["head_revision_id"]
            refs = self.db.execute("""SELECT source_object_id FROM memory_sources s
                JOIN memory_objects src ON src.object_id=s.source_object_id
                WHERE s.revision_id=? AND src.state='active' AND s.verification='verified'
                AND stance='support' ORDER BY source_object_id""", (rid,))
            head = Entry(rid, row["kind"], row["body"], row["conditions_json"],
                         tuple(r[0] for r in refs), "storage")
        return Item(item_id, self.scope, row["lock_version"], state, head)

    def create(self, kind: str, logical_key: str, variant: str, body: str, conditions: dict) -> str:
        item = uuid4().hex
        cur = self.db.execute("""INSERT INTO memory_items(item_id,scope_id,kind,logical_key,variant_key)
            VALUES(?,?,?,?,?) ON CONFLICT(scope_id,kind,logical_key,variant_key) DO NOTHING""",
                              (item, self.scope, kind, logical_key, variant))
        if cur.rowcount != 1:
            raise ConflictError("duplicate logical key")
        self._publish(item, 0, None, body, conditions)
        return item

    def revise(self, item: str, expected: int, body: str, conditions: dict) -> str:
        current = self.get(item)
        if current.lock_version != expected or current.head is None:
            raise ConflictError("stale or inactive item")
        if current.head.conditions_json != encode(conditions):
            raise ValueError("condition changes require a new variant")
        return self._publish(item, expected, current.head.revision_id, body, conditions)

    def replace_reviewed(self, item: str, expected: int, body: str, conditions: dict) -> str:
        row = self.db.execute("""SELECT i.head_revision_id,r.conditions_json,o.state
            FROM memory_items i JOIN memory_revisions r ON r.revision_id=i.head_revision_id
            JOIN memory_objects o ON o.object_id=r.revision_id
            WHERE i.scope_id=? AND i.item_id=? AND i.lock_version=?""",
            (self.scope, item, expected)).fetchone()
        if not row or row["state"] not in ("active", "suspended"):
            raise ConflictError("stale or closed review target")
        if row["conditions_json"] != encode(conditions):
            raise ValueError("different condition variant")
        return self._publish(item, expected, row["head_revision_id"], body, conditions, row["state"])

    def _publish(self, item, expected, old, body, conditions, prior="active"):
        rid = self.create_object("revision")
        stamp = now_ms()
        self.db.execute("""INSERT INTO memory_revisions
            (revision_id,item_id,scope_id,revision_no,body,conditions_json,valid_from_ms,recorded_ms,supersedes_id)
            SELECT ?,?,?,coalesce(max(revision_no),0)+1,?,?,?,?,? FROM memory_revisions WHERE item_id=?""",
                        (rid, item, self.scope, body, encode(conditions), stamp, stamp, old, item))
        cur = self.db.execute("""UPDATE memory_items SET head_revision_id=?,lock_version=lock_version+1
            WHERE item_id=? AND scope_id=? AND lock_version=? AND head_revision_id IS ?""",
                              (rid, item, self.scope, expected, old))
        if cur.rowcount != 1:
            raise ConflictError("version changed")
        if old:
            self._transition(old, prior, "superseded")
            self._invalidate_dependents(old)
        self._transition(rid, None, "active")
        return rid

    def _invalidate_dependents(self, rid: str) -> None:
        deps = Dependencies(self.db, self.scope, self.operation)
        for oid, scope in deps.downstream(rid):
            target = Items(self.db, scope, self.operation)
            if target.require_object(oid)["state"] != "active":
                continue
            target._transition(oid, "active", "suspended", "dependency_changed")
            self.db.execute("""UPDATE memory_items SET lock_version=lock_version+1
                WHERE head_revision_id=? AND scope_id=?""", (oid, scope))

    def block(self, item: str, expected: int, state: State, reason: str) -> str:
        """Block the head immediately. Deletion returns a persistent cleanup job ID."""
        if state not in (State.SUSPENDED, State.RETIRED, State.REVOKED, State.DELETING):
            raise ValueError("unsupported transition")
        row = self.db.execute("""SELECT i.head_revision_id,o.state FROM memory_items i
            JOIN memory_objects o ON o.object_id=i.head_revision_id
            WHERE i.item_id=? AND i.scope_id=? AND i.lock_version=?""",
                              (item, self.scope, expected)).fetchone()
        allowed = {State.ACTIVE}
        if state != State.SUSPENDED:
            allowed.add(State.SUSPENDED)
        if state == State.DELETING:
            allowed.update((State.REVOKED, State.RETIRED))
        if not row or row["state"] not in allowed:
            raise ConflictError("stale or blocked item")
        rid = row["head_revision_id"]
        self.db.execute("UPDATE memory_items SET lock_version=lock_version+1 WHERE item_id=?", (item,))
        self._transition(rid, row["state"], state, reason)
        self._invalidate_dependents(rid)
        if state == State.DELETING:
            job = uuid4().hex
            self.db.execute("""INSERT INTO memory_jobs(job_key,kind,source_ref,source_revision,status)
                VALUES(?,'delete',?,?,'pending')""", (job, item, rid))
            return job
        return rid

    def _transition(self, rid, prior, state, reason="publish"):
        if prior:
            cur = self.db.execute("UPDATE memory_objects SET state=? WHERE object_id=? AND state=? AND scope_id=?",
                                  (state, rid, prior, self.scope))
            if cur.rowcount != 1:
                raise ConflictError("state changed")
            self.db.execute("UPDATE memory_scopes SET context_epoch=context_epoch+1 WHERE scope_id=?", (self.scope,))
        self.db.execute("INSERT INTO memory_transitions VALUES(?,?,?,?,?,?,?,?)",
                        (uuid4().hex, rid, prior, state, "host", reason, self.operation, now_ms()))

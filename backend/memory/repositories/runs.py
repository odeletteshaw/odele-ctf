import json
from uuid import uuid4

from ..lineage import roots
from ..switch import require_dispatch
from ..working import WorkingState

from ..contracts import Checkpoint, ConflictError, Start
from ..database import now_ms
from .base import Repository, encode


class Runs(Repository):
    def start(self, start: Start) -> str:
        require_dispatch(self.db)
        kinds = dict(self.db.execute("SELECT scope_id,kind FROM memory_scopes WHERE scope_id IN (?,?)",
                                     (self.scope, start.project_id)))
        if kinds.get(self.scope) != "run" or kinds.get(start.project_id) != "project":
            raise ValueError("expected run and project scopes")
        self.db.execute("""INSERT INTO runs(run_id,project_id,session_id,mode,parent_run_id,
            parent_version,status,input_revision,started_ms) VALUES(?,?,?,?,?,?,'running',?,?)""",
                        (self.scope, start.project_id, start.session_id, start.mode,
                         start.parent_run_id, start.parent_version, start.input_revision, now_ms()))
        return self.scope

    def _running(self):
        if not self.db.execute("SELECT 1 FROM runs WHERE run_id=? AND status='running'", (self.scope,)).fetchone():
            raise ConflictError("run not open")

    def stage(self, kind: str, actor: str, data: dict) -> str:
        self._running()
        event = uuid4().hex
        self.db.execute("""INSERT INTO memory_events(run_id,event_id,kind,actor,sanitized_json,created_ms)
            VALUES(?,?,?,?,?,?)""", (self.scope, event, kind, actor, encode(data), now_ms()))
        return event

    def checkpoint(self, version: int | None = None) -> Checkpoint | None:
        row = self.db.execute("""SELECT run_id,version,through_seq,state_json FROM checkpoints
            WHERE run_id=? AND (? IS NULL OR version=?) ORDER BY version DESC LIMIT 1""",
                              (self.scope, version, version)).fetchone()
        return Checkpoint(*row) if row else None

    def publish(self, expected: int, events: tuple[str, ...], state: dict) -> str:
        self._running()
        last = self.checkpoint()
        if (last.version if last else 0) != expected or not events:
            raise ConflictError("stale or empty checkpoint")
        seq = last.through_seq if last else 0
        for event in events:
            seq += 1
            oid = self.create_object("observation", event)
            cur = self.db.execute("""UPDATE memory_events SET publish_seq=?,object_id=?
                WHERE run_id=? AND event_id=? AND publish_seq IS NULL""", (seq, oid, self.scope, event))
            if cur.rowcount != 1:
                raise ConflictError("event unavailable")
        self.db.execute("INSERT INTO checkpoints VALUES(?,?,?,?,1,?)",
                        (self.scope, expected + 1, seq, encode(state), now_ms()))
        return str(expected + 1)

    def lookup(self, project: str):
        row = self.db.execute("SELECT * FROM runs WHERE run_id=? AND project_id=?",
                              (self.scope, project)).fetchone()
        if not row:
            raise KeyError("unknown project run")
        return row

    def history(self, session_id: int | None = None, *, running_only: bool = False):
        return self.db.execute("""SELECT r.*,coalesce(max(c.version),0) AS version
            FROM runs r LEFT JOIN checkpoints c ON c.run_id=r.run_id
            WHERE r.project_id=? AND (? IS NULL OR r.session_id=?)
            AND (?=0 OR r.status='running') GROUP BY r.run_id ORDER BY r.rowid""",
            (self.scope, session_id, session_id, running_only)).fetchall()

    def archive(self, transcript: list) -> None:
        self._running()
        self.db.execute("INSERT INTO run_transcripts VALUES(?,?,?)",
                        (self.scope, encode(transcript), now_ms()))

    def close(self, status: str) -> None:
        self._running()
        if status=="completed":
            require_dispatch(self.db)
        if status not in ("completed", "failed", "cancelled", "interrupted"):
            raise ValueError("invalid terminal status")
        self.db.execute("UPDATE runs SET status=?,ended_ms=? WHERE run_id=?",
                        (status, now_ms(), self.scope))
        from ..formation import consolidate
        consolidate(self,status)
        # Project the terminal status in the same commit as candidates and the close receipt.
        # Only the current tool-free attempt owns this projection.
        task = self.db.execute("""SELECT id,state FROM sessions
            WHERE id=(SELECT session_id FROM runs WHERE run_id=?)
            AND json_valid(spec) AND json_extract(spec,'$.kind')='memory-task'""",
            (self.scope,)).fetchone()
        if task:
            from ..calls import installed
            state = json.loads(task["state"])
            if state.get("session_run")!=self.scope:
                raise ConflictError("task projection changed")
            state.update(status=status,done=True)
            if status=="completed" and installed(self.db):
                state["replies"] = self.db.execute("""SELECT count(*) FROM memory_calls
                    WHERE run_id=? AND outcome='returned' AND confirmation_id IS NOT NULL""",
                    (self.scope,)).fetchone()[0]
            self.db.execute("UPDATE sessions SET status=?,state=? WHERE id=?",
                            (status,encode(state),task["id"]))
        self.db.execute("""UPDATE node_attempts SET status='cancelled'
            WHERE run_id=? AND status='running'""", (self.scope,))

    def load_working(self, version: int | None = None) -> tuple[int, WorkingState]:
        """Rebuild damaged snapshots only from contiguous committed state deltas."""
        rows = self.db.execute("""SELECT version,state_json,schema_version,through_seq FROM checkpoints
            WHERE run_id=? AND (? IS NULL OR version<=?) ORDER BY version DESC""",
            (self.scope, version, version))
        target = next(rows, None)
        if not target or (version is not None and version != target["version"]):
            raise ConflictError("unavailable checkpoint")
        row = target
        while row:
            if row["schema_version"] != 1:
                raise ConflictError("unknown checkpoint schema")
            try:
                state = WorkingState.load(row["state_json"])
            except (ValueError, TypeError, KeyError, AttributeError):
                row = next(rows, None)
                continue
            seq = row["through_seq"]
            if target["version"] - row["version"] > target["through_seq"] - seq:
                raise ConflictError("inconsistent checkpoint sequence")
            events = self.db.execute("""SELECT publish_seq,kind,sanitized_json FROM memory_events
                WHERE run_id=? AND publish_seq>? AND publish_seq<=? ORDER BY publish_seq""",
                (self.scope, seq, target["through_seq"]))
            for event in events:
                seq += 1
                if seq != event["publish_seq"]:
                    raise ConflictError("event gap")
                if event["kind"] in ("observe", "propose"):
                    # A wave may publish several evidence records in one checkpoint.
                    continue
                try:
                    delta = json.loads(event["sanitized_json"])
                    state = state.change(delta["key"], event["kind"], delta["artifact_ref"])
                except (TypeError, KeyError, ValueError) as exc:
                    raise ConflictError("invalid recovery event") from exc
            if seq != target["through_seq"]:
                raise ConflictError("missing recovery event")
            # A later correction can invalidate a confirmation in an older snapshot.
            # Respect a new verification of the same step after the invalidation.
            invalid = {key for key, (_, status) in self.confirmations(seq).items() if status != "active"}
            for entry in state.progress:
                if entry.status == "confirmed" and entry.step.key in invalid:
                    state = state.change(entry.step.key, "invalidate")
            return target["version"], state
        raise ConflictError("no valid working checkpoint")

    def confirmations(self, seq: int) -> dict[str, tuple[str, str]]:
        rows = self.db.execute("""SELECT e.sanitized_json,o.object_id,o.state FROM memory_events e
            JOIN memory_objects o ON e.object_id=o.object_id
            WHERE e.run_id=? AND e.kind='confirm' AND e.publish_seq<=?
            ORDER BY e.publish_seq DESC""", (self.scope, seq))
        result = {}
        for row in rows:
            try:
                key = json.loads(row["sanitized_json"])["key"]
                if key in result:
                    continue
                oid,status = row["object_id"],row["state"]
                if status=="active":
                    try:
                        roots(self.db,(oid,))
                    except ConflictError:
                        status = "suspended"
                result[key] = (oid,status)
            except (TypeError, ValueError, KeyError) as exc:
                raise ConflictError("invalid confirmation event") from exc
        return result

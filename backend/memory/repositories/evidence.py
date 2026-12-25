from ..contracts import ConflictError
from ..database import now_ms
from .base import Repository


class Evidence(Repository):
    def attach(self, revision: str, source: str, group: str, stance: str, reviewer: str) -> None:
        target = self.require_object(revision)
        origin = self.require_object(source)
        if ((target["state"] != "active" and not (stance=="refute" and target["state"]=="suspended"))
                or origin["state"] != "active" or
                origin["object_kind"] not in ("observation", "declaration") or not group or not reviewer):
            raise ValueError("expected an active target and an independent reviewed source")
        old = self.db.execute("""SELECT stance,input_group_id,verification FROM memory_sources
            WHERE revision_id=? AND source_object_id=?""", (revision, source)).fetchone()
        if old:
            if tuple(old) != (stance, group, "verified"):
                raise ConflictError("conflicting evidence")
            return
        self.db.execute("INSERT INTO memory_sources VALUES(?,?,?,?,'verified',?,?)",
                        (revision, source, stance, group, now_ms(), reviewer))

    def counts(self, revision: str) -> dict[str, int]:
        self.require_object(revision)
        return dict(self.db.execute("""SELECT s.stance,count(DISTINCT s.input_group_id)
            FROM memory_sources s JOIN memory_objects o ON o.object_id=s.source_object_id
            WHERE s.revision_id=? AND s.verification='verified' AND o.state='active'
            GROUP BY s.stance""", (revision,)))

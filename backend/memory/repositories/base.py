import json
import sqlite3
from dataclasses import dataclass
from uuid import uuid4

from ..database import now_ms


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


@dataclass(frozen=True)
class Repository:
    db: sqlite3.Connection
    scope: str
    operation: str | None

    def create_object(self, kind: str, source_ref: str | None = None) -> str:
        oid = uuid4().hex
        self.db.execute("INSERT INTO memory_objects VALUES(?,?,?,'active',?,?)",
                        (oid, self.scope, kind, now_ms(), source_ref))
        return oid

    def require_object(self, oid: str) -> sqlite3.Row:
        row = self.db.execute("SELECT * FROM memory_objects WHERE scope_id=? AND object_id=?",
                              (self.scope, oid)).fetchone()
        if not row:
            raise KeyError("unknown scoped object")
        return row

import hashlib
from dataclasses import dataclass

from ..contracts import ConflictError
from ..database import now_ms
from .base import Repository, encode


@dataclass(frozen=True)
class Receipt:
    operation_id: str
    result_ref: str | None
    replayed: bool


class Receipts(Repository):
    def _digest(self, action, payload):
        return hashlib.sha256(encode([self.scope, action, payload]).encode()).hexdigest()

    def lookup(self, action: str, payload: dict) -> Receipt | None:
        row = self.db.execute("SELECT * FROM operation_receipts WHERE operation_id=?",
                              (self.operation,)).fetchone()
        if row:
            digest = self._digest(action,payload)
            if (row["scope_id"], row["request_digest"], row["status"]) != (self.scope, digest, "done"):
                raise ConflictError("operation ID already bound")
            return Receipt(row["operation_id"], row["result_ref"], True)
        return None

    def reserve(self, action: str, payload: dict) -> Receipt | None:
        prior = self.lookup(action,payload)
        if prior:
            return prior
        digest = self._digest(action,payload)
        self.db.execute("INSERT INTO operation_receipts VALUES(?,?,?,NULL,'pending',?)",
                        (self.operation, self.scope, digest, now_ms()))
        return None

    def finish(self, ref: str | None) -> Receipt:
        if ref is not None and (not isinstance(ref, str) or not ref or len(ref) > 128 or
                                any(not c.isascii() or not (c.isalnum() or c in "-_.:") for c in ref)):
            raise ValueError("return an opaque ID only")
        assert self.operation is not None
        cur = self.db.execute("""UPDATE operation_receipts SET status='done',result_ref=?
            WHERE operation_id=? AND scope_id=? AND status='pending'""", (ref, self.operation, self.scope))
        if cur.rowcount != 1:
            raise ConflictError("missing reservation")
        return Receipt(self.operation, ref, False)

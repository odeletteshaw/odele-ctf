import hashlib
import json
from dataclasses import asdict
from uuid import uuid4

from ..contracts import Candidate, ConflictError, Proposal
from ..database import now_ms
from .base import Repository, encode


class Candidates(Repository):
    def submit(self, proposal: Proposal) -> str:
        return self.submit_once(proposal)[0]

    def submit_once(self, proposal: Proposal) -> tuple[str, bool]:
        """Return the ID and whether this transaction inserted the draft."""
        data = asdict(proposal)
        refs = {k: sorted(set(data.pop(k))) for k in ("source_refs", "counter_refs")}
        data["conditions_json"] = encode(json.loads(proposal.conditions_json))
        for ids in refs.values():
            for oid in ids:
                self.require_object(oid)
        fingerprint = hashlib.sha256(encode([data, refs]).encode()).hexdigest()
        inserted = self.db.execute("""INSERT INTO memory_candidates
            (candidate_id,scope_id,rule_version,draft_json,source_refs_json,fingerprint,status)
            VALUES(?,?,'1',?,?,?,'pending') ON CONFLICT(scope_id,fingerprint) DO NOTHING""",
                        (uuid4().hex, self.scope, encode(data), encode(refs), fingerprint))
        row = self.db.execute("SELECT candidate_id,draft_json FROM memory_candidates WHERE scope_id=? AND fingerprint=?",
                              (self.scope, fingerprint)).fetchone()
        if row["draft_json"] == "{}":
            raise ConflictError("erased candidate")
        return row["candidate_id"], inserted.rowcount == 1

    def get(self, cid: str) -> Candidate:
        row = self.db.execute("SELECT * FROM memory_candidates WHERE candidate_id=? AND scope_id=?",
                              (cid, self.scope)).fetchone()
        if not row or row["draft_json"] == "{}":
            raise KeyError("unknown candidate")
        refs = {k: tuple(v) for k, v in json.loads(row["source_refs_json"]).items()}
        return Candidate(cid, self.scope, row["lock_version"], row["status"],
                         Proposal(**json.loads(row["draft_json"]), **refs))

    def decide(self, cid: str, expected: int, status: str, reviewer: str, reason: str) -> None:
        if status not in ("approved", "rejected"):
            raise ValueError("unknown decision")
        cur = self.db.execute("""UPDATE memory_candidates SET status=?,lock_version=lock_version+1
            WHERE scope_id=? AND candidate_id=? AND lock_version=? AND status='pending'""",
                              (status, self.scope, cid, expected))
        if cur.rowcount != 1:
            raise ConflictError("stale review")
        self.db.execute("""INSERT INTO consolidation_decisions
            (decision_id,candidate_id,operation_id,action,reason,reviewer,created_ms) VALUES(?,?,?,?,?,?,?)""",
                        (uuid4().hex, cid, self.operation, status, reason, reviewer, now_ms()))

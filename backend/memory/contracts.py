"""P1 host-side contracts. Clients receive a bound view, never a database handle."""
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Protocol

Refs = tuple[str, ...]


class State(StrEnum):
    ACTIVE = "active"
    SUSPENDED = "suspended"
    SUPERSEDED = "superseded"
    RETIRED = "retired"
    REVOKED = "revoked"
    DELETING = "deleting"
    DELETED = "deleted"


@dataclass(frozen=True, slots=True)
class Request:
    request_id: str
    deadline_ms: int


@dataclass(frozen=True, slots=True)
class Write(Request):
    operation_id: str


@dataclass(frozen=True, slots=True)
class Start:
    project_id: str
    session_id: int
    input_revision: str
    mode: Literal["new", "resume", "retry"] = "new"
    parent_run_id: str | None = None
    parent_version: int | None = None

    def __post_init__(self):
        if self.mode not in ("new", "resume", "retry"):
            raise ValueError("unknown start mode")
        if (self.mode == "new") != (self.parent_run_id is None):
            raise ValueError("invalid parent")
        if (self.mode == "resume") != (self.parent_version is not None):
            raise ValueError("resume requires a checkpoint")
        if self.parent_version is not None and self.parent_version < 1:
            raise ValueError("invalid checkpoint version")


@dataclass(frozen=True, slots=True)
class Node:
    node_id: str
    role: str
    depends_on: Refs = ()


@dataclass(frozen=True, slots=True)
class Checkpoint:
    run_id: str
    version: int
    through_seq: int
    state_json: str


@dataclass(frozen=True, slots=True)
class Query:
    purpose: str
    stage: str
    condition_refs: Refs
    keywords: Refs = ()


@dataclass(frozen=True, slots=True)
class Entry:
    revision_id: str
    kind: Literal["preference", "fact", "lesson", "episode"]
    body: str
    conditions_json: str
    source_refs: Refs
    reason: str


@dataclass(frozen=True, slots=True)
class Snapshot:
    wave_id: str
    global_epoch: int
    project_epoch: int
    run_epoch: int


@dataclass(frozen=True, slots=True)
class Recall:
    attempt_id: str
    snapshot: Snapshot
    status: Literal["ok", "empty", "unavailable"]
    entries: tuple[Entry, ...]
    binding_id: str = ""
    # Per-turn ranking hints. The bound query's purpose/stage/condition_refs are fixed
    # (they are identity/authorization); keywords may vary per request to re-rank the
    # already-authorized lesson set. Carried so assemble re-ranks with the same terms.
    keywords: Refs = ()


@dataclass(frozen=True, slots=True)
class Citation:
    """Only meaningful within the containing validated Context."""
    ref: int
    revision_id: str
    source_refs: Refs
    groups: int


@dataclass(frozen=True, slots=True)
class Context:
    attempt_id: str
    snapshot: Snapshot
    revision_ids: Refs
    dependency_ids: Refs
    rendered: str
    token_cost: int
    missing_required: Refs
    binding_id: str = ""
    available_tokens: int = 0
    citations: tuple[Citation, ...] = ()
    keywords: Refs = ()


@dataclass(frozen=True, slots=True)
class Proposal:
    kind: Literal["fact", "lesson"]
    logical_key: str
    claim: str
    conditions_json: str
    source_refs: Refs
    counter_refs: Refs = ()


@dataclass(frozen=True, slots=True)
class Feedback:
    target_kind: Literal["run", "request", "read"]
    target_id: str
    kind: Literal["helpful", "irrelevant", "incorrect", "missing", "verified"]
    evidence_ref: str | None = None


@dataclass(frozen=True, slots=True)
class Item:
    item_id: str
    scope_id: str
    lock_version: int
    state: State
    head: Entry | None


@dataclass(frozen=True, slots=True)
class Candidate:
    candidate_id: str
    scope_id: str
    lock_version: int
    status: Literal["pending", "approved", "rejected"]
    proposal: Proposal


class ConflictError(Exception):
    """Re-read before retrying a stale write or conflicting operation ID."""


class NodeMemory(Protocol):
    """Bound by the host to exactly one attempt. No administration methods."""
    @property
    def attempt_id(self) -> str: ...
    def recall(self, req: Request, query: Query) -> Recall: ...
    def observe(self, req: Write, kind: str, sanitized_json: str, sources: Refs) -> str: ...
    def propose(self, req: Write, proposal: Proposal) -> str: ...
    def feedback(self, req: Write, signal: Feedback) -> str: ...


class RunMemory(Protocol):
    """Scheduler view bound to one run. Results are local proxies, not wire objects."""
    @property
    def run_id(self) -> str: ...
    def open_wave(self, req: Write, nodes: tuple[Node, ...]) -> Snapshot: ...
    def bind(self, wave: Snapshot, node_id: str) -> NodeMemory: ...
    def assemble(self, req: Request, recall: Recall, available_tokens: int) -> Context: ...
    def validate_context(self, req: Request, context: Context) -> Literal["send", "rebuild", "pause"]: ...
    def commit_wave(self, req: Write, wave: Snapshot, expected_version: int,
                    completed: Refs, event_ids: Refs, state_json: str) -> Checkpoint: ...
    def close_run(self, req: Write, status: Literal["completed", "failed", "cancelled", "interrupted"]) -> int: ...


class MemoryManager(Protocol):
    """Trusted host and user control plane. Never exposed as an agent tool."""
    def items(self, req: Request, scope_id: str, *, after: str | None = None,
              limit: int = 50) -> tuple[Item, ...]: ...
    def candidates(self, req: Request, scope_id: str, *, after: str | None = None,
                   limit: int = 50) -> tuple[Candidate, ...]: ...
    def feedback(self, req: Write, run_id: str, signal: Feedback) -> str: ...
    def start_run(self, req: Write, start: Start) -> RunMemory: ...
    def checkpoint(self, req: Request, run_id: str, version: int) -> Checkpoint: ...
    def save_preference(self, req: Write, scope_id: str, key: str, value: str,
                        expected_version: int) -> str: ...
    def submit(self, req: Write, scope_id: str, proposal: Proposal) -> str: ...
    def review(self, req: Write, candidate_id: str, expected_version: int,
               decision: Literal["approve", "reject"], target_versions: tuple[tuple[str, int], ...]) -> str: ...
    def change_state(self, req: Write, item_id: str, expected_version: int,
                     action: Literal["suspend", "retire", "revoke"], reason: str) -> None: ...
    def impact(self, req: Request, item_id: str) -> Refs: ...
    def delete(self, req: Write, item_id: str, expected_version: int) -> str: ...
    def job_status(self, req: Request, job_key: str) -> str: ...

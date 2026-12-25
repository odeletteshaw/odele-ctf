"""One operation, one SQLite transaction, one durable result reference."""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from .contracts import ConflictError, Request, Write
from .database import transaction
from .repositories import Repositories
from .repositories.receipts import Receipt, Receipts


class Store:
    def __init__(self, path: Path):
        self.path = Path(path).resolve(strict=True)

    @contextmanager
    def read(self, scope: str, req: Request) -> Iterator[Repositories]:
        with transaction(self.path, req.deadline_ms, write=False) as db:
            yield Repositories(db, scope, None)

    def write(self, scope: str, req: Write, action: str, payload: dict,
              apply: Callable[[Repositories], str | None], *, create_scope: str | None = None) -> Receipt:
        """Pass the complete business payload, including actor and expected versions.

        Authenticate before calling. Callbacks must use only the given repositories,
        propagate errors and perform no external I/O. Never return content.
        """
        if not scope or not req.operation_id or not action:
            raise ValueError("missing operation identity")
        with transaction(self.path, req.deadline_ms, write=True) as db:
            if create_scope is not None:
                db.execute("INSERT INTO memory_scopes(scope_id,kind) VALUES(?,?) ON CONFLICT DO NOTHING",
                           (scope, create_scope))
            row = db.execute("SELECT kind FROM memory_scopes WHERE scope_id=?", (scope,)).fetchone()
            if not row or (create_scope is not None and row[0] != create_scope):
                raise ConflictError("unknown or incompatible scope")
            receipts = Receipts(db, scope, req.operation_id)
            prior = receipts.reserve(action, {"create_scope": create_scope, "payload": payload})
            if prior:
                return prior
            ref = apply(Repositories(db, scope, req.operation_id))
            return receipts.finish(ref)

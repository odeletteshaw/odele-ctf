"""Host-only prompt composition. Coalesce references inside one authorized request."""
from dataclasses import dataclass, replace

from .contracts import ConflictError, Context, Request
from .retrieval import Retrieval


@dataclass(frozen=True, slots=True)
class SharedBlock:
    rendered: str
    token_cost: int
    bindings: tuple[tuple[str, str], ...]


def shared_block(req: Request, nodes: tuple[tuple[Retrieval, Context], ...],
                 *, available_tokens: int) -> SharedBlock:
    """Validate immediately before a single shared send. Never reuse across sends.

    The caller has already reserved the full non-memory input, framing and output
    for that single request. Per-attempt contexts retain their own audit maps.
    """
    if not nodes or type(available_tokens) is not int or available_tokens < 0:
        raise ValueError("invalid shared request")
    first, reference = nodes[0]
    if first.access.strategy not in ("p1-text-v3","p1-text-v4"):
        raise ValueError("shared requests require compact references")
    if reference.token_cost > available_tokens:
        raise ConflictError("shared request over budget")
    bindings = {}
    for view, ctx in nodes:
        if (view.store.path != first.store.path or view.count is not first.count
                or replace(view.access, attempt=first.access.attempt, budget=first.access.budget) != first.access
                or ctx.attempt_id in bindings):
            raise PermissionError("independent sends required")
        if (replace(ctx, attempt_id=reference.attempt_id, binding_id=reference.binding_id,
                    available_tokens=reference.available_tokens) != reference):
            raise PermissionError("different reference sets")
        if view.validate_context(req,ctx) != "send":
            raise ConflictError("stale or incomplete context")
        bindings[ctx.attempt_id] = ctx.binding_id
    # Validate the wave and all attempt bindings together. A wave name alone
    # is not a run identity. Do not merge separate runs even within one project.
    with first.store.read(first.access.project,req) as r:
        db = r.items.db
        runs = set()
        for view,ctx in nodes:
            view.check_binding(db)
            row = db.execute("SELECT run_id,role FROM node_attempts WHERE attempt_id=?",
                             (ctx.attempt_id,)).fetchone()
            runs.add(tuple(row))
        if len(runs) != 1:
            raise PermissionError("different run or role")
    return SharedBlock(reference.rendered, reference.token_cost, tuple(bindings.items()))

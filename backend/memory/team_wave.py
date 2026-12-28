"""Host side of a team solve session's memory wave (R4 team roles).

The team DAG is planned at runtime, but P1 steps must be fixed. So a team session's run
uses one step per *role kind* (recon/explorer/expert/harvest/reporter) that is active for
the category; the wave opens one grant per *role id* (e.g. expert-web, expert-crypto),
each bound to its kind. The worker binds each role to its NodeClient and the host confirms
a kind's step once that kind's roles all complete.
"""

from .context import Budget
from .contracts import Node, Query, Request, Write
from .database import now_ms
from .ipc import MemoryServer, Policy
from .retrieval import Access
from .solve import BUDGET, active_keys, read, write
from .transaction import Store
from .working import Step

# Role kinds that do actual solve work. lead and ctf2 are orchestration (the lead plans,
# ctf2 fetches/submits), so they are not recovery steps.
SOLVE_KINDS = ("recon", "explorer", "expert", "harvest", "reporter")


def active_members(team, category):
    from agent.team_config import team_for_category
    return [m for m in team_for_category(team, category) if m.get("kind") in SOLVE_KINDS]


def team_steps(team, category):
    """Fixed step manifest: one step per active role kind, in canonical order, no deps."""
    kinds = []
    for member in active_members(team, category):
        kind = member.get("kind")
        if kind not in kinds:
            kinds.append(kind)
    kinds.sort(key=lambda k: SOLVE_KINDS.index(k) if k in SOLVE_KINDS else len(SOLVE_KINDS))
    return tuple(Step(kind, "1") for kind in kinds)


def team_policies(store: Store, project: str, run_id: str, team, category, *,
                  propose: bool = False, fields: tuple = ()):
    """One Policy per active role id, each bound to its kind (recall scoped by purpose)."""
    with store.read(project, read()) as r:
        facts, lessons = active_keys(r.runs.db, project)
    policies = []
    for member in active_members(team, category):
        kind = member.get("kind")
        node = Node(member.get("id"), kind)
        access = Access(project, "host", Query(kind, "session", ()), BUDGET,
                        facts=facts, lessons=lessons)
        policies.append(Policy(node, access, fields=fields, propose=propose))
    return tuple(policies)


def open_team_wave(store: Store, project: str, run_id: str, team, category, *,
                   propose: bool = False, fields: tuple = ()):
    """Open the multi-node wave for a team session's active roles.

    Returns ``(server, peer, grants)`` — one grant per active role id. A failure here
    closes the server before raising so no thread leaks.
    """
    policies = team_policies(store, project, run_id, team, category,
                             propose=propose, fields=fields)
    if not policies:
        raise ValueError("no active solve roles for the category")
    server = MemoryServer(store, project, run_id)
    try:
        peer, grants = server.open_wave(write(), policies)
    except BaseException:
        server.close()
        raise
    return server, peer, grants


def seal_team_wave(store: Store, project: str, run_id: str, server) -> None:
    """Seal a multi-node team wave: publish staged observations/proposals, mark the role
    attempts completed, and close the server.

    The standard commit_wave/publish_results are unavailable here — commit_wave forbids
    multi-node publication without metering, and publish_results needs model-call
    receipts the solve path does not record. Publishing directly makes the proposals
    visible to consolidate_proposals at close.
    """
    def seal(repos):
        db = repos.runs.db
        version, state = repos.runs.load_working()
        staged = tuple(row[0] for row in db.execute(
            "SELECT event_id FROM memory_events WHERE run_id=? AND publish_seq IS NULL",
            (run_id,)).fetchall())
        if staged:
            repos.runs.publish(version, staged, state.dump())
        db.execute("UPDATE node_attempts SET status='completed' "
                   "WHERE run_id=? AND status='running'", (run_id,))

    store.write(run_id, write(), "seal_team", {}, seal)
    server.close()

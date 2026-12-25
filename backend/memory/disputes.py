"""Project-local review groups derived from durable drafts and the current head."""
from collections import defaultdict
from dataclasses import asdict
import json

from .contracts import ConflictError, State
from .formation import digest
from .repositories.base import encode


def variant(p):
    return p.kind,p.logical_key,encode(json.loads(p.conditions_json))


def groups(r):
    result = defaultdict(list)
    for cid, in r.items.db.execute("""SELECT candidate_id FROM memory_candidates
            WHERE scope_id=? AND status='pending' ORDER BY candidate_id""",(r.items.scope,)):
        c = r.candidates.get(cid)
        result[variant(c.proposal)].append(c)
    return result


def head_for(r,key):
    return r.items.db.execute("""SELECT i.item_id,i.lock_version,i.head_revision_id,v.body,o.state
        FROM memory_items i JOIN memory_revisions v ON i.head_revision_id=v.revision_id
        JOIN memory_objects o ON o.object_id=v.revision_id
        WHERE i.scope_id=? AND i.kind=? AND i.logical_key=? AND v.conditions_json=?
        AND o.state IN ('active','suspended')""",(r.items.scope,*key)).fetchone()


def verified(r,p,stance):
    from .longterm import _claim, _source
    refs = p.source_refs if stance=="support" else p.counter_refs
    valid = {}
    for ref in refs:
        try:
            valid[ref] = _source(r,ref,_claim(p),stance)
        except (ConflictError,KeyError,TypeError,ValueError):
            continue
    return valid


def protect(r,p):
    """Run inside the same write transaction that makes a new draft visible."""
    head = head_for(r,variant(p))
    if not head:
        return
    if p.claim==head["body"]:
        counters = verified(r,p,"refute")
        if not counters:
            return
        for ref,group in counters.items():
            r.evidence.attach(head["head_revision_id"],ref,group,"refute","owner")
        reason = "verified_refutation"
    elif verified(r,p,"support"):
        reason = "contradictory_candidate"
    else:
        return
    if head["state"]=="active":
        r.items.block(head["item_id"],head["lock_version"],State.SUSPENDED,reason)


def inspect_group(r,members):
    """Bind the owner's decision to every draft, evidence check and target version."""
    key = variant(members[0].proposal)
    head = head_for(r,key)
    values = {c.proposal.claim for c in members}
    if head:
        values.add(head["body"])
    if len(values)<2 and not any(c.proposal.counter_refs for c in members):
        return None
    evidence = []
    refuted = set()
    for c in members:
        p = c.proposal
        counters = verified(r,p,"refute")
        if counters:
            refuted.add(p.claim)
        evidence.append((asdict(c),verified(r,p,"support"),counters))
    if len(values)<2 and not refuted:
        return None
    published = None
    if head:
        sources = r.items.db.execute("""SELECT s.source_object_id,s.stance,s.verification,o.state
            FROM memory_sources s JOIN memory_objects o ON o.object_id=s.source_object_id
            WHERE revision_id=? ORDER BY s.source_object_id""",(head["head_revision_id"],))
        published = [dict(head),[tuple(row) for row in sources]]
    stamp = digest([r.items.scope,evidence,published])
    return dict(snapshot=stamp,members=[c.candidate_id for c in members],
                refuted=[c.candidate_id for c in members if c.proposal.claim in refuted])


def reject(r,c,reason):
    r.candidates.decide(c.candidate_id,c.lock_version,"rejected","owner",reason)
    r.items.db.execute("""UPDATE legacy_map SET target_ref=NULL
        WHERE status='quarantined' AND target_ref=?""",(c.candidate_id,))


def adjudicate(r,c,expected,decision,snapshot):
    if c.status!="pending" or c.lock_version!=expected:
        raise ConflictError("stale candidate")
    members = groups(r)[variant(c.proposal)]
    conflict = inspect_group(r,members)
    if not conflict:
        if snapshot is not None:
            raise ConflictError("dispute changed")
        if decision=="reject":
            reject(r,c,"reject")
        return
    if snapshot!=conflict["snapshot"]:
        raise ConflictError("review all conflicting claims together")
    if decision!="reject" and c.candidate_id in conflict["refuted"]:
        raise ConflictError("unresolved counterevidence")
    # Keep same-valued independent drafts for separate evidence verification.
    for other in members:
        if decision=="reject" or other.proposal.claim!=c.proposal.claim:
            reject(r,other,"joint_reject_all" if decision=="reject" else "joint_alternative")


def reconcile_existing(store,project):
    """Upgrade old active heads with pending contradictory evidence on host startup."""
    from .lifecycle import write
    with store.read(project,write()) as r:
        # Avoid writing a receipt on every clean restart, including migrated stores.
        pending = groups(r)
        if not any((head := head_for(r,key)) and head["state"]=="active" and
                   inspect_group(r,members) for key,members in pending.items()):
            return
    def apply(r):
        for members in groups(r).values():
            for c in members:
                protect(r,c.proposal)
    store.write(project,write(),"reconcile_disputes",{},apply)

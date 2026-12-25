"""Host-only publication of a full set of model results in one checkpoint."""
import re
from uuid import uuid4

from . import calls
from .contracts import ConflictError, Proposal
from .formation import digest, proof, verify_event
from .lineage import link_confirmation
from .longterm import _claim


def projections(products):
    result = {}
    for key,product in products.items():
        data = product.project()
        result[key] = dict(product=data,artifact_ref=proof(data["group"],_claim(product.proposed)))
        if product.event_id is not None:
            result[key]["proposal_event"] = product.event_id
    return result


def statement(charges):
    if charges is None:
        return None
    charges = tuple(tuple(row) for row in charges)
    seen = set()
    for row in charges:
        if (len(row) not in (3,4) or not isinstance(row[0],str) or not re.fullmatch("[0-9a-f]{64}",row[0])
                or row[0] in seen or any(type(n) is not int or not 0<=n<2**63 for n in row[1:])):
            raise ConflictError("invalid usage statement")
        seen.add(row[0])
    return tuple(sorted(charges))


def publish(run,wave,expected,members,products,revisions,charges,observations):
    """All attempt states are staged in the caller's transaction and still invisible."""
    db = run.db
    version,state = run.load_working()
    if version!=expected or not calls.installed(db):
        raise ConflictError("missing receipts or stale checkpoint")
    if charges is not None:
        rows = db.execute("""SELECT attempt_id,receipt,input_tokens,output_tokens,reconciliation,outcome,confirmation_id
            FROM memory_calls WHERE run_id=?""",(run.scope,)).fetchall()
        # The statement is cumulative. Only unbound calls belong to this publication.
        pending = [r[0] for r in rows if r[6] is None]
        if (len(pending)!=len(members) or set(pending)!=set(members.values())
                or any(not r[1] or r[4]!="matched" or r[5]!="returned" for r in rows)
                or tuple(sorted(tuple(r[1:4]) for r in rows))!=tuple(line[:3] for line in charges)):
            raise ConflictError("unreconciled session usage")
    steps = {p.step.key:p.step for p in state.progress if p.status=="started"}
    if not members.keys()<=steps.keys() or not products.keys()<=members.keys():
        raise ConflictError("unexpected wave step")
    if revisions and revisions.keys()!=members.keys():
        raise ConflictError("missing review revision")
    events = {}
    for key,attempt in sorted(members.items()):
        if not db.execute("""SELECT 1 FROM memory_calls WHERE run_id=? AND attempt_id=?
                AND outcome='returned' AND confirmation_id IS NULL""",(run.scope,attempt)).fetchone():
            raise ConflictError("missing node response")
        if revisions:
            sent = {x[0] for x in db.execute("""SELECT revision_id FROM memory_reads
                    WHERE run_id=? AND attempt_id=? AND stage='sent'""",(run.scope,attempt))}
            if sent!={revisions[key]} or steps[key].revision!=revisions[key]:
                raise ConflictError("unexpected review source")
        data = products.get(key) or dict(artifact_ref=uuid4().hex)
        if charges is not None:
            data = dict(data,statement_digest=digest(charges))
        state = state.change(key,"confirm",data["artifact_ref"])
        event = run.stage("confirm","host",dict(key=key,**data))
        db.execute("UPDATE memory_events SET wave_id=?,attempt_id=? WHERE run_id=? AND event_id=?",
                   (wave,attempt,run.scope,event))
        events[key] = event
    result = run.publish(version,(*observations,*events.values()),state.dump())
    for key,event in events.items():
        proposal = products.get(key,{}).get("proposal_event")
        if proposal is not None:
            if proposal not in observations or observations[proposal]!=members[key]:
                raise ConflictError("foreign or missing batch proposal")
            fields = dict(products[key]["product"])
            fields.pop("group")
            verify_event(db,run.scope,proposal,_claim(Proposal(**fields,source_refs=())))
        attempt = link_confirmation(run,event,key,steps[key],proposal)
        if attempt!=members[key]:
            raise ConflictError("node attempt changed")
        calls.bind_result(db,run.scope,event,attempt)
    return result

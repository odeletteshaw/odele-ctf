"""One dispatch per host nonce. Only the parent transport may acknowledge delivery."""
import hashlib
import json
from pathlib import Path
import re
from uuid import uuid4

from . import billing
from .contracts import ConflictError, Write
from .database import now_ms
from .metering import parse_usage
from .lineage import roots, output_ref
from .repositories.base import encode

DDL = Path(__file__).with_name("migrations").joinpath("calls.sql").read_text()


def installed(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_calls'").fetchone())


def bind_result(db,run,event,attempt=None):
    """Attach successful returns to the host confirmation in its publication transaction."""
    if not installed(db):
        return
    db.execute("""UPDATE memory_calls SET confirmation_id=(
        SELECT object_id FROM memory_events WHERE run_id=? AND event_id=?
        AND kind='confirm' AND actor='host' AND publish_seq IS NOT NULL)
        WHERE run_id=? AND (? IS NULL OR attempt_id=?) AND outcome='returned'
        AND confirmation_id IS NULL AND attempt_id IN (
            SELECT attempt_id FROM node_attempts WHERE run_id=? AND status='completed')""",
        (run,event,run,attempt,attempt,run))


def prepare(db,run,view,ctx,plan,candidates):
    """Called atomically with validation, including when no memory was selected."""
    nonce = plan["nonce"]
    base,prompt = plan["base"],plan["prompt"]
    if (not re.fullmatch("[0-9a-f]{32}",nonce) or plan["candidates"]!=candidates
            or any(type(n) is not int or n<0 for n in (base,prompt))
            or (not ctx.revision_ids and base!=prompt) or not set(ctx.revision_ids)<=set(candidates)):
        raise ConflictError("dispatch plan changed")
    key = ctx.attempt_id+":"+nonce
    args = (run,ctx.attempt_id,encode(candidates),encode(ctx.revision_ids),ctx.token_cost,base,prompt)
    db.execute(DDL)
    billing.ensure(db)
    old = db.execute("""SELECT run_id,attempt_id,candidates,selected,block_tokens,base_tokens,prompt_tokens,outcome
                      FROM memory_calls WHERE request_id=?""",(key,)).fetchone()
    if old:
        if tuple(old)!=(*args,"pending"):
            raise ConflictError("dispatch already bound")
    else:
        started = now_ms()
        billing.reserve(db,key,view.access.project,started,prompt,base,not ctx.revision_ids)
        db.execute("""INSERT INTO memory_calls(request_id,run_id,attempt_id,candidates,selected,
            block_tokens,base_tokens,prompt_tokens,started_ms) VALUES(?,?,?,?,?,?,?,?,?)""",(key,*args,started))
    # Allocate the complete block, including header/framing. These are not provider charges.
    lines = ctx.rendered.splitlines()[1:]
    weights = [max(1,view.count(line)) for line in lines]
    total = sum(weights)
    costs = {}
    used = cumulative = 0
    for rid,weight in zip(ctx.revision_ids,weights,strict=True):
        cumulative += weight
        share = ctx.token_cost*cumulative//total
        costs[rid] = share-used
        used = share
    return key,costs


def acknowledge(server,grant,nonce,response,outcome,counted_output,*,expected_model=None):
    """Persist provider metadata and sent reads together, even for discarded returns."""
    if (server._tokens.get(grant.attempt)!=grant.token or outcome not in ("returned","discarded","failed")
            or (counted_output is not None and (type(counted_output) is not int or counted_output<0))):
        raise ConflictError("invalid dispatch acknowledgment")
    key = grant.attempt+":"+nonce
    model = response.get("model")
    if not isinstance(model,str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}",model):
        raise ConflictError("unknown response model")
    identifier = response.get("id")
    receipt = hashlib.sha256(identifier.encode()).hexdigest() if isinstance(identifier,str) and identifier.strip() else None
    usage = None
    check = "missing"
    if "usage" in response and isinstance(response["usage"],dict) and set(response["usage"])!={"total_tokens"}:
        try:
            usage = parse_usage(response)
            check = "matched"
        except (KeyError,ValueError,TypeError):
            check = "mismatch"
    elif "usage" in response and not isinstance(response["usage"],dict):
        check = "mismatch"
    routed = expected_model is None or model==expected_model
    if not routed:
        check = "mismatch"
    req = Write(uuid4().hex,now_ms()+5000,"delivery:"+key)
    answer = response.get("answer")
    fingerprint = output_ref(answer) if isinstance(answer,str) and answer.strip() else None
    payload = dict(fingerprint=fingerprint,request=key,model=model,receipt=receipt,usage=response.get("usage"),
                   outcome=outcome,count=counted_output,expected=expected_model)

    def save(r):
        db = r.runs.db
        row = db.execute("""SELECT * FROM memory_calls WHERE run_id=? AND attempt_id=? AND request_id=?
            AND outcome='pending'""",(server.run_id,grant.attempt,key)).fetchone()
        if not row:
            raise ConflictError("unregistered call")
        selected = json.loads(row["selected"])
        costs = dict(db.execute("""SELECT revision_id,token_cost FROM memory_reads WHERE run_id=?
            AND attempt_id=? AND request_id=? AND stage='validated'""",(server.run_id,grant.attempt,key)))
        if set(selected)!=set(costs) or sum(costs.values())!=row["block_tokens"]:
            raise ConflictError("validation differs from injection")
        status = check
        if usage and (usage.input_tokens!=row["prompt_tokens"] or usage.output_tokens!=counted_output):
            status = "mismatch"
        billing.ensure(db)
        if receipt and db.execute("SELECT 1 FROM memory_billing WHERE receipt=?",(receipt,)).fetchone():
            status = "duplicate"
        if selected and fingerprint and outcome=="returned" and status in ("matched","missing"):
            oid = r.runs.create_object("summary",fingerprint)
            db.executemany("INSERT INTO context_dependencies VALUES(?,?,'requires')",
                           [(oid,rid) for rid in selected])
        if status!="duplicate" and routed:
            for rid,cost in costs.items():
                db.execute("INSERT INTO memory_reads VALUES(?,?,?,?,?,'sent','host',?)",
                           (uuid4().hex,server.run_id,grant.attempt,key,rid,cost))
        db.execute("""UPDATE memory_calls SET outcome=?,returned_ms=?,reconciliation=?,model=?,receipt=?,
            input_tokens=?,output_tokens=?,total_tokens=?,cached_input=?,counted_output=? WHERE request_id=?""",
            (outcome if status not in ("duplicate","mismatch") else "discarded",now_ms(),status,model,
             receipt if status!="duplicate" else None,usage.input_tokens if usage else None,
             usage.output_tokens if usage else None,usage.total_tokens if usage else None,
             usage.cached_input if usage else None,counted_output,key))
        billing.acknowledge(db,key)
        return status

    status = server.store.write(server.run_id,req,"transport.return",payload,save).result_ref
    if status in ("duplicate","mismatch"):
        raise ConflictError("unreconciled model call")
    return key


def report(db,project,offset,limit):
    """Run and node outcomes are live joins. Never infer task quality from a response."""
    durable = billing.installed(db)
    if not installed(db):
        if durable:
            totals,ledger = billing.report(db,project,offset,limit)
            return dict(calls=[],billing=ledger,call_totals=totals)
        return dict(calls=[],billing=[],call_totals=dict(total=0,retained=0,erased=0,unsettled=0,
                                             priced=0,known_nano_usd=0,cost_nano_usd=None,known_tokens=0,pending=0,discarded=0,matched=0,missing=0,
                                             conflicts=0,empty=0,input_tokens=0,output_tokens=0,
                                             statement_matched=0,statement_tokens=None,total_tokens=0,added_tokens=0))
    base = """ FROM memory_calls c JOIN runs t ON t.run_id=c.run_id
        JOIN node_attempts n ON n.attempt_id=c.attempt_id AND n.run_id=t.run_id
        LEFT JOIN memory_events e ON e.object_id=c.confirmation_id AND e.run_id=c.run_id
            AND e.attempt_id=c.attempt_id AND e.kind='confirm' AND e.actor='host'
        WHERE t.project_id=?"""
    totals,ledger = billing.report(db,project,offset,limit)
    rows = db.execute("""SELECT c.*,json_extract(e.sanitized_json,'$.statement_digest') statement_digest,n.node_id,n.wave_id,n.status node_status,t.status run_status,t.session_id,
        (SELECT f.kind FROM memory_feedback f WHERE f.run_id=c.run_id AND f.actor='owner'
            AND f.target_kind='request' AND f.target_id=c.request_id ORDER BY f.rowid DESC LIMIT 1) rating,
        (SELECT f.kind FROM memory_feedback f WHERE f.run_id=c.run_id AND f.actor='owner'
            AND f.target_kind='run' AND f.target_id=c.run_id ORDER BY f.rowid DESC LIMIT 1) run_rating"""
        +base+" ORDER BY c.rowid DESC LIMIT ? OFFSET ?",(project,limit,offset))
    calls = []
    rows = list(rows)
    proofs = {}
    if durable and rows:
        ids = [billing.charge_id(x["request_id"]) for x in rows]
        proofs = dict(db.execute("""SELECT charge_id,statement_digest FROM memory_billing
            WHERE project_id=? AND charge_id IN (SELECT value FROM json_each(?))""",(project,encode(ids))))
        if len(proofs)!=len(ids):
            raise ConflictError("missing billing entry")
    for row in rows:
        call = dict(row)
        call["charge_id"] = billing.charge_id(call["request_id"])
        if durable:
            call["statement_digest"] = proofs[call["charge_id"]]
        for field in ("candidates","selected"):
            call[field] = json.loads(row[field])
        call["sent"] = [dict(x) for x in db.execute("""SELECT x.read_id,x.revision_id,x.token_cost,
             (SELECT f.kind FROM memory_feedback f WHERE f.run_id=x.run_id AND f.actor='owner'
              AND f.target_kind='read' AND f.target_id=x.read_id ORDER BY f.rowid DESC LIMIT 1) rating
             FROM memory_reads x WHERE x.request_id=? AND x.run_id=? AND x.stage='sent' ORDER BY x.rowid""",
             (row["request_id"],row["run_id"]))]
        call["result_status"] = "unconfirmed"
        if row["confirmation_id"]:
            try:
                roots(db,(row["confirmation_id"],))
                call["result_status"] = "confirmed"
            except ConflictError:
                call["result_status"] = "review"
        calls.append(call)
    return dict(calls=calls,call_totals=totals,billing=ledger)

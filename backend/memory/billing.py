"""Project accounting survives session erasure. All writes use the host SQLite transaction."""
from dataclasses import asdict, dataclass
import hashlib
from pathlib import Path
import re

from .contracts import ConflictError
from .database import now_ms
from .formation import digest
from .switch import recovery, mode

DDL = Path(__file__).with_name("migrations").joinpath("billing.sql").read_text()


def charge_id(key):
    return hashlib.sha256(("billing-v1:"+key).encode()).hexdigest()


def installed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_billing'").fetchone() is not None


# Also used for read-only compatibility before the first write on an existing store.
LEGACY = """SELECT c.request_id,t.project_id,c.started_ms,NULL erased_ms,c.prompt_tokens,
    c.prompt_tokens-c.base_tokens added_tokens,c.selected='[]' empty_context,c.outcome,c.reconciliation,
    c.receipt,c.input_tokens,c.output_tokens,c.counted_output,
    CASE WHEN c.reconciliation='matched' AND c.receipt IS NOT NULL
         THEN json_extract(e.sanitized_json,'$.statement_digest') END statement_digest,
    c.returned_ms,NULL nano_usd FROM memory_calls c JOIN runs t USING(run_id)
    LEFT JOIN memory_events e ON e.object_id=c.confirmation_id AND e.run_id=c.run_id
        AND e.attempt_id=c.attempt_id AND e.kind='confirm' AND e.actor='host'"""


def ensure(db):
    if installed(db):
        return
    if not db.in_transaction:
        raise ConflictError("billing upgrade requires a transaction")
    db.execute(DDL)
    db.execute("CREATE INDEX memory_billing_project ON memory_billing(project_id,started_ms)")
    for row in db.execute(LEGACY):
        key,*facts,returned,_ = row
        db.execute("INSERT INTO memory_billing VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (charge_id(key),*facts,returned if facts[-1] else None,None))


def reserve(db,key,project,started,prompt,base,empty):
    db.execute("""INSERT INTO memory_billing(charge_id,project_id,started_ms,prompt_tokens,
        added_tokens,empty_context,outcome,reconciliation) VALUES(?,?,?,?,?,?,'pending','unknown')""",
        (charge_id(key),project,started,prompt,prompt-base,empty))


def acknowledge(db,key):
    fields = "outcome,reconciliation,receipt,input_tokens,output_tokens,counted_output"
    cur = db.execute(f"""UPDATE memory_billing SET ({fields})=(
        SELECT {fields} FROM memory_calls WHERE request_id=?)
        WHERE charge_id=? AND outcome='pending' AND erased_ms IS NULL AND statement_digest IS NULL""",
        (key,charge_id(key)))
    if cur.rowcount!=1:
        raise ConflictError("missing or settled dispatch")


def detach(db,project,keys):
    ensure(db)
    stamp = now_ms()
    for key, in keys:
        cur = db.execute("""UPDATE memory_billing SET erased_ms=? WHERE project_id=?
            AND charge_id=? AND erased_ms IS NULL""",(stamp,project,charge_id(key)))
        if cur.rowcount!=1:
            raise ConflictError("unaccounted dispatch")


@dataclass(frozen=True)
class Bill:
    charge_id: str
    receipt: str
    input_tokens: int
    output_tokens: int
    nano_usd: int | None = None

    def __post_init__(self):
        if (any(type(v) is not str or not re.fullmatch("[0-9a-f]{64}",v) for v in (self.charge_id,self.receipt))
                or any(type(n) is not int or not 0<=n<2**63 for n in (self.input_tokens,self.output_tokens))
                or not self.input_tokens or self.input_tokens+self.output_tokens>=2**63
                or (self.nano_usd is not None and (type(self.nano_usd) is not int or not 0<=self.nano_usd<2**63))):
            raise ConflictError("malformed billing record")


def _apply(db,project,lines,proof):
    for line in lines:
        row = db.execute("SELECT * FROM memory_billing WHERE project_id=? AND charge_id=?",
                         (project,line.charge_id)).fetchone()
        if (not row or row["reconciliation"] in ("duplicate","mismatch")
                or row["receipt"] not in (None,line.receipt)
                or row["prompt_tokens"]!=line.input_tokens
                or row["input_tokens"] not in (None,line.input_tokens)
                or row["counted_output"] not in (None,line.output_tokens)
                or row["output_tokens"] not in (None,line.output_tokens)
                or (line.nano_usd is not None and row["nano_usd"] not in (None,line.nano_usd))
                or db.execute("SELECT 1 FROM memory_billing WHERE receipt=? AND charge_id<>?",
                              (line.receipt,line.charge_id)).fetchone()):
            raise ConflictError("unknown, conflicting or reused charge")
        db.execute("""UPDATE memory_billing SET receipt=?,input_tokens=?,output_tokens=?,
            statement_digest=coalesce(statement_digest,?),settled_ms=coalesce(settled_ms,?),
            nano_usd=coalesce(nano_usd,?) WHERE charge_id=?""",
            (line.receipt,line.input_tokens,line.output_tokens,proof,now_ms(),line.nano_usd,line.charge_id))


def reconcile(store,project,req,lines):
    """Trusted host only. Submit externally verified lines, including late bills for closed calls."""
    lines = tuple(lines)
    if any(type(line) is not Bill for line in lines):
        raise ConflictError("invalid billing line")
    lines = tuple(sorted(lines,key=lambda line:line.charge_id))
    if not lines or len({x.charge_id for x in lines})!=len(lines) or len({x.receipt for x in lines})!=len(lines):
        raise ConflictError("empty or duplicate billing statement")
    payload = [asdict(x) for x in lines]
    proof = digest(payload)
    def apply(r):
        db = r.items.db
        if mode(db) not in ("p1","recovery") or not db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_calls'").fetchone():
            raise ConflictError("billing unavailable")
        ensure(db)
        active = {charge_id(key) for key, in db.execute("""SELECT request_id FROM memory_calls
            JOIN runs USING(run_id) WHERE project_id=? AND status='running'""",(project,))}
        if any(x.charge_id in active for x in lines):
            raise ConflictError("active dispatch")
        _apply(db,project,lines,proof)
        return proof
    return store.write(project,req,"billing.reconcile",payload,apply).result_ref


def record_run(store,project,run,req,charges):
    """Persist an exact statement independently of candidate publication and task success."""
    def apply(r):
        db = r.runs.db
        r.runs.lookup(project)
        if recovery(db) or not db.execute("SELECT 1 FROM sqlite_master WHERE name='memory_calls'").fetchone():
            raise ConflictError("billing unavailable")
        ensure(db)
        rows = db.execute("""SELECT request_id,receipt,input_tokens,output_tokens,reconciliation,outcome
            FROM memory_calls WHERE run_id=?""",(run,)).fetchall()
        if (not rows or any(not x[1] or x[4]!="matched" or x[5]!="returned" for x in rows)
                or tuple(sorted(tuple(x[1:4]) for x in rows))!=tuple(x[:3] for x in charges)):
            raise ConflictError("unreconciled session usage")
        ids = {x[1]:charge_id(x[0]) for x in rows}
        _apply(db,project,[Bill(ids[x[0]],*x) for x in charges],digest(charges))
        return digest(charges)
    return store.write(run,req,"billing.statement",dict(project=project,charges=charges),apply).result_ref


def report(db,project,offset,limit):
    durable = installed(db)
    source = "memory_billing" if durable else "("+LEGACY+")"
    base = f" FROM {source} WHERE project_id=?"
    totals = dict(db.execute("""SELECT count(*) total,
        count(*) FILTER(WHERE erased_ms IS NULL) retained,
        count(erased_ms) erased,
        count(*) FILTER(WHERE outcome='pending' AND statement_digest IS NULL) pending,
        count(statement_digest) statement_matched,
        count(*) FILTER(WHERE outcome='discarded') discarded,
        count(*) FILTER(WHERE reconciliation='matched') matched,
        count(*) FILTER(WHERE reconciliation='missing') missing,
        count(*) FILTER(WHERE reconciliation IN ('mismatch','duplicate')) conflicts,
        count(*) FILTER(WHERE reconciliation='matched' AND empty_context) empty,
        coalesce(sum(input_tokens) FILTER(WHERE reconciliation='matched'),0) input_tokens,
        coalesce(sum(output_tokens) FILTER(WHERE reconciliation='matched'),0) output_tokens,
        coalesce(sum(added_tokens) FILTER(WHERE reconciliation='matched'),0) added_tokens,
        coalesce(sum(input_tokens+output_tokens) FILTER(WHERE statement_digest IS NOT NULL),0) known_tokens,
        count(nano_usd) priced,coalesce(sum(nano_usd),0) known_nano_usd"""+base,(project,)).fetchone())
    totals["total_tokens"] = totals["input_tokens"]+totals["output_tokens"]
    totals["unsettled"] = totals["total"]-totals["statement_matched"]
    totals["statement_tokens"] = totals["known_tokens"] if totals["total"] and not totals["unsettled"] else None
    totals["cost_nano_usd"] = totals["known_nano_usd"] if totals["total"]==totals["priced"]>0 else None
    identity = "charge_id" if durable else "request_id"
    rows = db.execute(f"""SELECT {identity},started_ms,erased_ms,outcome,reconciliation,receipt,
        prompt_tokens,input_tokens,output_tokens,statement_digest,nano_usd"""+base+
        f" ORDER BY started_ms DESC,{identity} LIMIT ? OFFSET ?",(project,limit,offset))
    records = [dict(row) for row in rows]
    if not durable:
        for row in records:
            row["charge_id"] = charge_id(row.pop("request_id"))
    return totals,records


def release_totals(db):
    """Check the entire image, including erased sessions and late provider statements."""
    has_calls = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_calls'").fetchone()
    retained = {}
    if has_calls:
        for key,project,prompt,receipt,n,m,state,outcome in db.execute("""
                SELECT c.request_id,r.project_id,c.prompt_tokens,c.receipt,c.input_tokens,
                       c.output_tokens,c.reconciliation,c.outcome
                FROM memory_calls c JOIN runs r USING(run_id)"""):
            retained[charge_id(key)] = project,prompt,receipt,n,m,state,outcome
    total = tokens = cost = 0
    if installed(db):
        for key,project,erased,prompt,receipt,n,m,price,proof,stamp,state,outcome,counted in db.execute("""
                SELECT charge_id,project_id,erased_ms,prompt_tokens,receipt,input_tokens,
                       output_tokens,nano_usd,statement_digest,settled_ms,reconciliation,outcome,
                       counted_output FROM memory_billing"""):
            if state in ("duplicate","mismatch"):
                raise ValueError("conflicting billing receipt")
            if not proof or not stamp or not receipt or n is None or m is None:
                raise ValueError("unsettled billing")
            if price is None:
                raise ValueError("unpriced billing")
            if (n!=prompt or counted not in (None,m)
                    or not all(re.fullmatch("[0-9a-f]{64}",x) for x in (key,receipt,proof))
                    or any(type(x) is not int or x<0 for x in (price,n,m))):
                raise ValueError("invalid billing evidence")
            original = retained.pop(key,None)
            if ((erased is None)!=(original is not None) or (original and (
                    original[:2]!=(project,prompt) or original[5:]!=(state,outcome)
                    or any(a is not None and a!=b for a,b in zip(original[2:5],(receipt,n,m)))))):
                raise ValueError("billing differs from session")
            total += 1
            tokens += n+m
            cost += price
    if retained:
        raise ValueError("missing billing ledger entries")
    return dict(calls=total,tokens=tokens,nano_usd=cost)

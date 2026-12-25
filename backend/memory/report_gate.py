"""Host-only control for the report console. No live provider or production route."""
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import time

from fastapi import HTTPException

from scripts.memory_bundle import Observation
from scripts.memory_canary import Window, route
from scripts.memory_sampling import Runner, private, pinned
from .api import read
from .billing import charge_id, record_run
from .lifecycle import write
from .build import build_id
from .context import byte_estimate
from .contracts import ConflictError
from .formation import digest
from .metering import Call, Charge, parse_usage, reconcile_statement
from .report_console import LocalReport
from .repositories.base import encode

MODEL = "offline-drill"


@dataclass(frozen=True)
class Provider:
    folder: Path
    input_rate: int
    output_rate: int
    count = staticmethod(byte_estimate)

    def send_metered(self,text,key):
        from uuid import uuid4
        answer = LocalReport.answer(text)
        n,m = self.count(text),self.count(answer)
        response = dict(model=MODEL,id=uuid4().hex,answer=answer,
                        usage=dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m))
        charge = Charge(usage=parse_usage(response),currency="USD",nano=n*self.input_rate+m*self.output_rate)
        # Independent provider export survives a lost reply. Never persist prompt text here.
        with (self.folder/key).open("x") as out:
            print(encode(dict(input_hash=digest(text),answer_hash=digest(answer),
                              charge=charge.model_dump())),file=out)
            out.flush()
            os.fsync(out.fileno())
        return response


@dataclass(frozen=True)
class Sample:
    folder: Path
    registry: Path
    case: str
    repeat: int
    arm: str
    score: object  # private judge receives case and actual answers only


class ReportGate:
    def __init__(self,ledger,ticket,trust,votes,sample=None):
        self.ledger,self.ticket,self.trust,self.votes = ledger,ticket,trust,votes
        self.sample = sample
        self.interactive = sample is None
        self.strategy = ticket["strategy"]
        info = ledger.info
        if (info["mode"]!=("interactive" if self.interactive else "drill")
                or info["model"]!=MODEL or ledger.policy.currency!="USD"
                or not info.get("permit") or info["permit"]["trust"]!=trust.model_dump()
                or info["build"]!=ticket["build"] or ticket["mode"]!=info["mode"]):
            raise ValueError("wrong report authority")
        if sample:
            runner = Runner(sample.folder,sample.registry,ledger)
            self.strategy = runner.arms[sample.arm]
            if runner.plan.token_source!="byte_estimate" or runner.plan.experiment!="report-http-drill":
                raise ValueError("wrong counter")
        with ledger.transaction() as (db,_):
            db.execute("CREATE TABLE IF NOT EXISTS report_pause(id INTEGER PRIMARY KEY, paused INTEGER)")
            db.execute("INSERT OR IGNORE INTO report_pause VALUES(1,0)")
            db.execute("""CREATE TABLE IF NOT EXISTS report_delivery(
                charge_id TEXT PRIMARY KEY, run TEXT, node TEXT, input_hash TEXT, answer_hash TEXT,
                receipt TEXT UNIQUE, nano INTEGER, tokens INTEGER, slot TEXT)""")

    def pause(self,value):
        with self.ledger.transaction() as (db,_):
            db.execute("UPDATE report_pause SET paused=?",(int(value),))

    def status(self):
        with self.ledger.transaction() as (db,row):
            paused = bool(db.execute("SELECT paused FROM report_pause").fetchone()[0])
            stop = db.execute("SELECT stopped FROM canary WHERE release=?",(self.ticket["release"],)).fetchone()
            matched = db.execute("SELECT count(*) FROM report_delivery").fetchone()[0]
            p = self.ledger.policy
            return dict(paused=paused,stopped=(stop and stop[0]) or ("revoked" if row["revoked"] else
                        "expired" if time.time()>=p.expires else None),interactive=self.interactive,
                        matched=matched,max_calls=p.max_calls,max_tokens=p.max_tokens,max_nano=p.max_nano,
                        **{k:row[k] for k in ("calls","tokens","nano","pending")})

    def check(self,project,window=None):
        ledger = self.ledger
        if (ledger.info["build"]!=build_id() or ledger.info["permit"]["trust"]!=self.trust.model_dump()
                or os.environ.get("ODELE_REPORT_TASKS")!="governed"):
            raise ValueError("configuration changed")
        decision = route(ledger,self.ticket,self.trust,self.votes,project,window)
        if decision["action"]!="observe_only" or decision["reason"]!="drill":
            raise ValueError("route stopped")
        with ledger.transaction() as (db,row):
            ledger.check(row)
            if db.execute("SELECT paused FROM report_pause").fetchone()[0]:
                raise HTTPException(409,"模拟发送已暂停，未发送新请求")
        if self.sample:
            private(self.sample.registry)
            pinned(self.sample.registry,ledger.info["pin"],ledger.info["registration"])

    def paired_window(self,project,runner):
        """Consume each completed A/C pair once, in pair completion order."""
        with self.ledger.transaction() as (db,_):
            seq,last = db.execute("SELECT seq,observed FROM canary WHERE release=?",
                                  (self.ticket["release"],)).fetchone()
            seen,pairs = {},[]
            for raw, in db.execute("SELECT observation FROM events ORDER BY rowid"):
                observation = Observation.model_validate_json(raw)
                if observation.arm not in ("A","C"):
                    continue
                key = (observation.case,observation.repeat)
                arms = seen.setdefault(key,{})
                arms[observation.arm] = observation.trial
                if len(arms)==2:
                    pairs.append((arms["A"],arms["C"]))
        size = self.ledger.policy.min_pairs
        pairs = pairs[seq*size:(seq+1)*size]
        now = int(time.time())
        if len(pairs)<size or now<=last:
            return
        labels = {(c.case,x.query):set(x.relevant) for c in runner.plan.cases for x in c.labels}
        window = Window(release=self.ticket["release"],project=project,sequence=seq+1,observed=now,
            pairs=size,baseline_tokens=sum(a.input_tokens+a.output_tokens for a,c in pairs),
            candidate_tokens=sum(c.input_tokens+c.output_tokens for a,c in pairs),
            regressions=sum(a.passed and not c.passed for a,c in pairs),
            errors=sum(c.outcome!="completed" for a,c in pairs),
            boundary_events=sum(t.boundary_events for pair in pairs for t in pair),
            invalid_memory=sum(len(set(t.sent)-labels[c.case,t.query]) for a,c in pairs for t in c.traces),
            inconsistent=False)
        self.check(project,window)

    def configure(self,plan):
        def access(job):
            a = job.access
            if self.strategy=="none":
                return replace(a,facts=())
            return replace(a,strategy=self.strategy)
        return replace(plan,model=MODEL,jobs=tuple(replace(j,access=access(j)) for j in plan.jobs))

    def execute(self,project,source,op,options,launch):
        self.check(project)
        ledger,s = self.ledger,self.sample
        if s:
            if set(options)!={"title"} or not callable(s.score):
                raise ValueError("only fresh registered tasks")
            runner = Runner(s.folder,s.registry,ledger)
            self.paired_window(project,runner)
            case = runner.cases[s.case]
            if (runner.arms[s.arm]!=self.strategy or (case.team=="parallel")!=source.team
                    or [x.query for x in case.labels]!=[f"report-{r.number}" for r in source.reports]):
                raise ValueError("task differs from registered scope")
            slot = encode([s.case,s.repeat,s.arm])
            result = {}
            def evaluate(strategy,raw,invoke):
                control = Delivery(self,project,slot,invoke,case)
                result.update(launch(source,op,options,control))
                if result["status"]!="completed" or len(control.traces)!=len(case.labels):
                    raise ConflictError("incomplete sample")
                return dict(passed=s.score(s.case,control.answers),outcome="completed",
                            boundary_events=control.violations,traces=control.traces)
            trial = runner.execute(s.case,s.repeat,s.arm,encode(source.model_dump()).encode(),evaluate)
            self.paired_window(project,runner)
            return dict(result,trial=trial.model_dump())
        slot = "web:"+op
        with ledger.transaction() as (db,row):
            if row["active"] or row["pending"]:
                raise HTTPException(409,"已有任务执行中或费用待核对")
            db.execute("UPDATE control SET active=?",(slot,))
        try:
            start,receipts = time.monotonic(),[]
            def invoke(n,m,send):
                return ledger.dispatch(slot,start,receipts,MODEL,ledger.policy.max_tokens,120000,n,m,send)
            return launch(source,op,options,Delivery(self,project,slot,invoke,None))
        finally:
            with ledger.transaction() as (db,_):
                db.execute("UPDATE control SET active=NULL WHERE active=? AND pending=0",(slot,))


class Delivery:
    """One host operation. The child receives only the simulator and its statement folder."""
    def __init__(self,gate,project,slot,invoke,case):
        self.gate,self.project,self.slot,self.invoke = gate,project,slot,invoke
        self.ledger = gate.ledger
        self.answers,self.charges,self.traces = {},[],[]
        self.forbidden = {x.query:set(x.forbidden) for x in case.labels} if case else {}
        self.violations = 0
        self.folder = self.ledger.vault/"provider"
        self.folder.mkdir(exist_ok=True,mode=0o700)

    def bind(self,plan):
        p = self.ledger.policy
        return replace(self.gate.configure(plan),control=self,
                       provider=lambda run:Provider(self.folder,p.input_nano,p.output_nano),
                       statement=lambda run:tuple(self.charges))

    def dispatch(self,service,run,node,n,m,send):
        if set(send.selected) & self.forbidden.get(node,set()):
            self.gate.pause(True)
            raise ConflictError("forbidden selection blocked")
        self.gate.check(self.project)
        def transport(model,limit,output):
            # Recheck after durable worst-case reservation, before Worker receives its nonce.
            self.gate.check(self.project)
            response = send(model,limit,output)
            usage = parse_usage(response)
            key = charge_id(send.request_id)
            record = json.loads((self.folder/key).read_bytes())
            if (record["input_hash"]!=send.input_hash or record["answer_hash"]!=digest(response["answer"])
                    or usage.input_tokens!=n or usage.model!=MODEL or usage.output_tokens>m):
                raise ConflictError("provider boundary changed")
            sample = self.gate.sample
            call = Call(registration=self.ledger.info["registration"],case=sample.case if sample else "web",
                        repeat=sample.repeat if sample else 0,arm=sample.arm if sample else "C",
                        call=len(self.charges),usage=usage)
            bill = reconcile_statement(call.model_dump_json().encode(),encode(record["charge"]).encode(),
                                       self.ledger.policy)
            self.charges.append((usage.receipt,n,usage.output_tokens,bill["nano"]))
            # The next node may be denied before publish_results sees this wave.
            record_run(service.store,self.project,run,write(),tuple(sorted(self.charges)))
            with self.ledger.transaction() as (db,_):
                db.execute("INSERT INTO report_delivery VALUES(?,?,?,?,?,?,?,?,?)",
                           (key,run,node,send.input_hash,record["answer_hash"],usage.receipt,
                            bill["nano"],usage.total_tokens,self.slot))
            return response
        return self.invoke(n,m,transport)

    def observe(self,service,run,rows):
        with service.store.read(self.project,read()) as r:
            db = r.runs.db
            for answer,t in rows:
                row = db.execute("""SELECT request_id,selected,candidates,receipt,block_tokens FROM memory_calls
                    JOIN node_attempts USING(run_id,attempt_id) WHERE run_id=? AND node_id=?
                    AND outcome='returned' AND reconciliation='matched'""",(run,t.query)).fetchone()
                if not row:
                    raise ConflictError("missing returned call")
                sent = {x[0] for x in db.execute("""SELECT revision_id FROM memory_reads
                    WHERE request_id=? AND stage='sent'""",(row[0],))}
                if (row[3]!=self.charges[len(self.traces)][0] or json.loads(row[1])!=t.selected
                        or json.loads(row[2])!=t.candidates or sent!=set(t.sent) or row[4]!=t.memory_tokens):
                    raise ConflictError("trace mismatch")
                self.violations += len(sent & self.forbidden.get(t.query,set()))
                self.answers[t.query] = answer
                self.traces.append(t)
        self.gate.check(self.project)
        if self.violations:
            self.gate.pause(True)
            raise ConflictError("forbidden memory sent")

"""Owner console for local, tool-free report checks. No provider settings from HTTP."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import calls
from .api import ConsoleRoute, Operation, read
from .context import Budget, byte_estimate, parse_card
from .contracts import ConflictError, Query
from .formation import digest
from .inputs import capture_user
from .lineage import roots
from .repositories.base import encode
from .repositories.runs import Runs
from .retrieval import Access
from .session_tasks import Job, Plan, SPEC
from .switch import mode
from .transaction import Store

MODEL = "local-report-mock-v1"
Frequency = Literal["daily","weekly","monthly","quarterly","yearly"]
PERIODS = ("daily","weekly","monthly","quarterly","yearly")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid",strict=True)


class Report(Strict):
    number: int = Field(ge=1,le=999999)
    frequency: Frequency | None = None


class Source(Strict):
    reports: list[Report] = Field(min_length=1,max_length=48)
    team: bool
    memory: bool

    @model_validator(mode="after")
    def distinct(self):
        if len({v.number for v in self.reports})!=len(self.reports):
            raise ValueError("报告编号不能重复")
        return self


class Create(Operation):
    source: Source


class Restart(Operation):
    run_id: str = Field(pattern="^[a-f0-9]{32}$")
    version: int = Field(ge=1)
    action: Literal["resume","retry"]
    reset: list[str] = Field(default_factory=list,max_length=48)
    memory: bool | None = None


@dataclass(frozen=True)
class LocalReport:
    bill: Path
    count = staticmethod(byte_estimate)

    @staticmethod
    def answer(text):
        lines = text.splitlines()
        report = json.loads(lines[1])
        frequency = report["fields"].get("frequency")
        if frequency is None:
            for line in lines[3:]:
                card = parse_card(line)
                if card.get("key")=="frequency" and card.get("kind")=="fact":
                    frequency = card["claim"]
        return frequency if frequency in PERIODS else "unknown"

    def send(self,text):
        answer = self.answer(text)
        rid = uuid4().hex
        n,m = self.count(text),self.count(answer)
        with self.bill.open("a") as out:
            print(encode([hashlib.sha256(rid.encode()).hexdigest(),n,m,0]),file=out)
        return dict(id=rid,model=MODEL,answer=answer,
                    usage=dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m))


def make_plan(project,source,folder):
    raw = encode(source.model_dump())
    event = digest([MODEL,project,raw])
    jobs = []
    for row in source.reports:
        key = f"report-{row.number}"
        fields = dict(name=str(row.number))
        if row.frequency:
            fields["frequency"] = row.frequency
        document = encode(dict(template=2,fields=fields))
        data = capture_user(project,key,event+"-source",document)
        prompt = (capture_user(project,key,event+"-check","Check reporting frequency"),)
        # A supplied value is independent evidence. Never use recalled text as its source.
        extract = source.memory and row.frequency is not None
        access = Access(project,"host",Query("report","summary",()),Budget(4096,128,512,128),
                        facts=("frequency",) if source.memory and not row.frequency else (),
                        conditions=(("template",2),))
        jobs.append(Job(key,prompt if extract else (*prompt,data),access,
                        data if extract else None,"frequency" if extract else None))
    def statement(run):
        return [json.loads(line) for line in (folder/run).read_text().splitlines()]
    return Plan(tuple(jobs),MODEL,lambda run:LocalReport(folder/run),statement,
                batch_size=4 if source.team else 1,report_json=raw)


def installed(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_report_inputs'").fetchone()


def load_source(db,project,sid,rid,gate=None):
    if not installed(db):
        raise KeyError(sid)
    row = db.execute("""SELECT source_json FROM memory_report_inputs JOIN runs USING(run_id)
        WHERE project_id=? AND session_id=? AND run_id=?""",(project,sid,rid)).fetchone()
    if not row:
        raise KeyError(sid)
    source = Source.model_validate_json(row[0])
    run = Runs(db,rid,None)
    _,initial = run.load_working(1)
    plan = make_plan(project,source,None)
    if gate:
        plan = gate.configure(plan)
    if tuple(x.step for x in initial.progress)!=plan.steps(project):
        raise ConflictError("changed report manifest")
    return source


def receipts(db,project,sid,rid):
    """Expose only scoped calls and sent reads. A copied confirmation keeps its original call."""
    if not calls.installed(db):
        return []
    rows = db.execute("""WITH RECURSIVE inherited(id) AS (
        SELECT object_id FROM memory_events WHERE run_id=? AND kind='confirm' AND publish_seq IS NOT NULL
        UNION SELECT d.provider_id FROM context_dependencies d JOIN inherited ON d.consumer_id=inherited.id
             WHERE d.kind='derived_from')
        SELECT c.run_id,c.request_id,n.node_id,c.outcome,c.confirmation_id,c.total_tokens,b.nano_usd,b.statement_digest IS NOT NULL AS settled
        FROM memory_calls c JOIN runs r USING(run_id) JOIN node_attempts n USING(run_id,attempt_id)
        LEFT JOIN memory_billing b ON b.receipt=c.receipt AND b.project_id=r.project_id
        WHERE r.project_id=? AND r.session_id=? AND (c.run_id=? OR c.confirmation_id IN inherited)
        ORDER BY c.rowid""",(rid,project,sid,rid))
    result = []
    for row in rows:
        call = dict(row)
        oid = call.pop("confirmation_id")
        valid = False
        if oid:
            try:
                roots(db,(oid,))
                valid = True
            except ConflictError:
                pass
        call.update(inherited=row["run_id"]!=rid,valid=valid,reads=[])
        for item in db.execute("""SELECT x.read_id,x.revision_id,i.item_id,i.logical_key,i.lock_version,
                v.revision_no,o.state,v.body,i.head_revision_id
            FROM memory_reads x JOIN memory_revisions v ON v.revision_id=x.revision_id
            JOIN memory_items i USING(item_id) JOIN memory_objects o ON o.object_id=x.revision_id
            WHERE x.request_id=? AND x.run_id=? AND x.stage='sent' AND i.scope_id=?""",
            (row["request_id"],row["run_id"],project)):
            entry = dict(item)
            current = entry.pop("head_revision_id")==entry["revision_id"]
            body = entry.pop("body")
            entry["current"] = current and entry["state"]=="active"
            if valid and entry["current"] and body in PERIODS:
                entry["frequency"] = body
            call["reads"].append(entry)
        result.append(call)
    return result


def report_router(controller,gate=None):
    manager = controller.manager
    project = manager.memory_project
    store = Store(manager.path)
    router = APIRouter(prefix="/api/report-tasks",route_class=ConsoleRoute)

    def enabled():
        return (os.environ.get("ODELE_REPORT_TASKS")==("governed" if gate else "mock") and manager.memory_mode=="p1"
                and mode(manager._db)=="p1")

    def require():
        if not enabled():
            raise HTTPException(503,"本地模拟报告任务未启用，或数据库不在 P1 模式")

    @router.get("")
    def index():
        with manager._persistence:
            if not enabled():
                return dict(enabled=False,tasks=[])
            rows = []
            if installed(manager._db):
                rows = manager._db.execute("""SELECT r.session_id,r.run_id,r.status FROM runs r
                    JOIN memory_report_inputs USING(run_id) JOIN sessions s ON s.id=r.session_id
                    WHERE r.project_id=? AND r.run_id=json_extract(s.state,'$.session_run')
                    ORDER BY r.rowid DESC""",(project,)).fetchall()
            return dict(enabled=True,governance=gate.status() if gate else None,tasks=[dict(id=s,run_id=r,status=t) for s,r,t in rows])

    @router.get("/{sid}")
    def detail(sid: int):
        with manager._persistence:
            require()
            session = controller.get_session(sid)
            if not session or session.spec!=SPEC:
                raise KeyError(sid)
            rid = session.state["session_run"]
            with store.read(project,read()) as r:
                db = r.items.db
                source = load_source(db,project,sid,rid,gate)
                history = [dict(row) for row in db.execute("""SELECT run_id,mode,status FROM runs
                    WHERE session_id=? AND project_id=? ORDER BY rowid DESC""",(sid,project))]
                return dict(source=source.model_dump(),run_id=rid,history=history,
                            progress=manager.session_progress(session,history=True),
                            calls=receipts(db,project,sid,rid))

    if gate and gate.interactive:
        @router.post("/control/pause")
        def pause(paused: bool):
            require()
            gate.pause(paused)
            return gate.status()

    def execute(source,op,**options):
        require()
        if gate:
            return gate.execute(project,source,op,options,launch)
        return launch(source,op,options)

    def launch(source,op,options,control=None):
        with TemporaryDirectory(prefix="report-bill-") as tmp:
            plan = make_plan(project,source,Path(tmp))
            if control:
                plan = control.bind(plan)
            try:
                session = controller.run_memory_task(plan,request_id="report:"+op,**options)
            except (EOFError,ConnectionError,TimeoutError) as exc:
                raise HTTPException(503,"模拟任务中断，请在列表中核对最新检查点") from exc
            return dict(id=session.id,run_id=session.state["session_run"],status=session.state["status"])

    @router.post("")
    def create(body: Create):
        return execute(body.source,body.operation_id,title=f"报告周期核对 · {len(body.source.reports)} 份")

    @router.post("/{sid}")
    def restart(sid: int,body: Restart):
        require()
        with store.read(project,read()) as r:
            source = load_source(r.items.db,project,sid,body.run_id,gate)
            if body.action=="resume":
                if body.memory is not None or Runs(r.items.db,body.run_id,None).lookup(project)["status"]!="interrupted":
                    raise ConflictError("only interrupted reports can resume unchanged")
            elif body.reset:
                raise ConflictError("retry cannot inherit progress")
            elif body.memory is not None:
                source = source.model_copy(update={"memory":body.memory})
        return execute(source,body.operation_id,session_id=sid,action=body.action,
                       expected=(body.run_id,body.version),reset=tuple(body.reset))
    return router

"""Ordinary P1 session boundaries. Transcripts are display-only, never checkpoint input."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from uuid import uuid4

from .contracts import ConflictError, Request, Start, Write
from .database import now_ms
from .lineage import attempt_inputs, link_event
from .repositories.base import encode
from .repositories.runs import Runs
from .repositories.receipts import Receipts
from .runtime import RunService
from .switch import mode
from .transaction import Store
from .working import Progress, Step, WorkingState

GOAL = "ordinary-session-v1"
DEFAULT = (Step("session","1"),)
# Fine-grained single-agent solve steps (R4): the solve loop, then the writeup. Each is
# confirmed by the host as the worker reports it, so an interrupted session can re-do only
# the unfinished step instead of the whole run.
SOLVE_STEPS = (Step("solve","1"), Step("report","1",("solve",)))


def write():
    return Write(uuid4().hex,now_ms()+5000,uuid4().hex)


def original(spec):
    clean = dict(spec)
    clean.pop("prior_attempts",None)
    if isinstance(clean.get("context"),str):
        base,marker,_ = clean["context"].partition("[用户补充] ")
        if marker:
            clean["context"] = base.rstrip()
    return clean


def terminal(state):
    if state["status"]=="solved":
        return "completed"
    if state["status"] in ("failed","error"):
        return "failed"
    return "interrupted"


def close(db,project,sid,run_id,state):
    run = Runs(db,run_id,None)
    row = run.lookup(project)
    if row["session_id"]!=sid:
        raise ConflictError("wrong session")
    if row["status"]!="running":
        return
    status = terminal(state)
    version,working = run.load_working()
    if working.goal_ref!=GOAL:
        raise ConflictError("wrong session workflow")
    if status=="completed" and not working.complete:
        # A terminal event only attests the overall session, never individual agent steps.
        if (tuple(p.step for p in working.progress)==DEFAULT
                and working.progress[0].status in ("started","review")
                and "session" not in run.confirmations(run.checkpoint().through_seq)):
            inputs = set()
            try:
                for attempt,phase in db.execute("SELECT attempt_id,status FROM node_attempts WHERE run_id=?",(run_id,)):
                    if phase!="completed":
                        raise ConflictError("incomplete session node")
                    inputs.update(attempt_inputs(db,run_id,attempt))
            except ConflictError:
                run.close("interrupted")
                return
            artifact = uuid4().hex
            updated = working.change("session","confirm",artifact)
            event = run.stage("confirm","host",dict(key="session",artifact_ref=artifact))
            run.publish(version,(event,),updated.dump())
            link_event(db,run_id,event,inputs)
            from .calls import bind_result
            bind_result(db,run_id,event)
        else:
            status = "interrupted"
    run.close(status)


@dataclass(frozen=True)
class Launch:
    operation: str
    payload: dict
    create: bool
    report_json: str | None = None

    @classmethod
    def task(cls,project,request_id,session,action,manifest,expected,reset,create,report_json=None):
        if request_id is None:
            request_id = uuid4().hex
        if not isinstance(request_id,str) or not request_id.strip() or len(request_id)>256:
            raise ValueError("invalid task request ID")
        operation = "task-start:"+sha256(encode([project,request_id]).encode()).hexdigest()
        # New sessions have no assigned identity at the caller. Subsequent operations
        # are pinned to the original session and caller-supplied parent checkpoint.
        target = [session.title,session.category,session.folder] if create else session.id
        payload = dict(target=target,action=action,expected=expected,
                       steps=[(s.key,s.revision) for s in manifest],reset=sorted(reset))
        if report_json is not None:
            payload["report_digest"] = sha256(report_json.encode()).hexdigest()
        return cls(operation,payload,create,report_json)

    def lookup(self,store,project):
        with store.read(project,write()) as r:
            prior = Receipts(r.runs.db,project,self.operation).lookup("session.transition",
                     dict(create_scope="project",payload=self.payload))
            if prior:
                return prior.result_ref
        return None


def transition(path,project,old,new,action,steps=None,expected=None,*,launch=None):
    """Archive, checkpoint, and replace the session projection, or roll back all three."""
    service = RunService(Store(path),project)
    req = write()
    if launch:
        req = replace(req,operation_id=launch.operation)
    sid = old.id
    base = dict(new.spec)
    if "base_context" in new.state:
        base["context"] = new.state["base_context"]
    if not base.get("context"):
        base.pop("context",None)
    revision = sha256(encode(base).encode()).hexdigest()
    previous = old.state.get("session_run")
    transcript = encode(old.transcript)
    if action not in ("new","retry","resume"):
        raise ValueError("invalid transition")

    def apply(repos):
        db = repos.runs.db
        if mode(db)!="p1":
            raise ConflictError("session storage unavailable")
        if launch and launch.create:
            db.execute("""INSERT INTO sessions(id,category,title,folder,status,spec,state,transcript,
                created_at,updated_at) VALUES(?,?,?,?,'preparing',?,?,'[]',?,?)""",
                (sid,old.category,old.title,old.folder,encode(old.spec),encode(old.state),
                 old.created_at,old.updated_at))
        saved = db.execute("SELECT state FROM sessions WHERE id=?",(sid,)).fetchone()
        if not saved or json.loads(saved[0] or "{}").get("session_run")!=previous:
            raise ConflictError("stale session")
        runs = repos.runs.history(sid)
        if (runs[-1]["run_id"] if runs else None)!=previous:
            raise ConflictError("unrelated session history")
        parent = previous
        version = None
        manifest = steps
        kind = action
        if previous:
            if action=="new":
                raise ConflictError("session already initialized")
            run = Runs(db,previous,req.operation_id)
            if expected is not None and expected!=(previous,runs[-1]["version"]):
                raise ConflictError("checkpoint changed")
            if runs[-1]["status"]=="running":
                if not old.state.get("done"):
                    raise ConflictError("session still running")
                close(db,project,sid,previous,old.state)
            if action=="resume" or manifest is None:
                checkpoint,source = run.load_working()
                if action=="resume":
                    version = checkpoint
                if manifest is None:
                    manifest = tuple(p.step for p in source.progress)
        elif action!="new":
            if expected is not None:
                raise ConflictError("no checkpoint")
            # Pre-migration history gets an archive identity, never invented progress.
            parent = uuid4().hex
            db.execute("INSERT INTO memory_scopes(scope_id,kind) VALUES(?,'run')",(parent,))
            archived = Runs(db,parent,req.operation_id)
            archived.start(Start(project,sid,"archive-only"))
            archived.close(terminal(old.state))
            kind = "retry"
        elif old.state.get("reviews"):
            raise ConflictError("cannot overwrite prior history")
        if parent:
            db.execute("INSERT INTO run_transcripts VALUES(?,?,?)",(parent,transcript,now_ms()))
        actual = DEFAULT if manifest is None else tuple(manifest)
        initial = WorkingState(GOAL,tuple(Progress(step) for step in actual))
        start = Start(project,sid,revision,kind,parent,version)
        rid = service.create_in(repos,start,initial)
        if launch and launch.report_json is not None:
            db.execute("""CREATE TABLE IF NOT EXISTS memory_report_inputs(
                run_id TEXT PRIMARY KEY NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                source_json TEXT NOT NULL)""")
            db.execute("INSERT INTO memory_report_inputs VALUES(?,?)",(rid,launch.report_json))
        if actual==DEFAULT:
            run = Runs(db,rid,req.operation_id)
            v,state = run.load_working()
            if state.ready:
                event = run.stage("begin","host",dict(key="session",artifact_ref=None))
                run.publish(v,(event,),state.change("session","begin").dump())
        new.state.update(session_run=rid,status="preparing",done=False)
        db.execute("""UPDATE sessions SET spec=?,state=?,transcript='[]',status='preparing',
                      flag=NULL,updated_at=? WHERE id=?""",
                   (encode(new.spec),encode(new.state),now_ms()/1000,sid))
        return rid

    payload = launch.payload if launch else dict(session=sid,parent=previous,action=action,
        revision=revision,transcript_hash=sha256(transcript.encode()).hexdigest())
    receipt = service.store.write(project,req,"session.transition",payload,apply,create_scope="project")
    if receipt.replayed:
        # A competing host won the reservation. It alone owns dispatch.
        raise ConflictError("launch already claimed")
    return receipt.result_ref


def progress(path,project,sid,run_id,history=False):
    with Store(path).read(project,Request(uuid4().hex,now_ms()+3000)) as r:
        db = r.runs.db
        run = Runs(db,run_id,None)
        row = run.lookup(project)
        if row["session_id"]!=sid:
            raise ConflictError("wrong session")
        version,state = run.load_working()
        if state.goal_ref!=GOAL:
            raise ConflictError("not an ordinary session")
        cp = db.execute("SELECT created_ms FROM checkpoints WHERE run_id=? AND version=?",
                        (run_id,version)).fetchone()
        result = dict(run_id=run_id,mode=row["mode"],status=row["status"],version=version,
                      saved_ms=cp[0],parent_version=row["parent_version"],steps=[],ready=list(state.ready))
        for p in state.progress:
            status = "review" if p.status=="started" and row["status"]!="running" else p.status
            result["steps"].append(dict(key=p.step.key,status=status))
        if history:
            result["archives"] = [dict(x) for x in db.execute("""SELECT r.run_id,r.mode,r.status,
                a.archived_ms,json_array_length(a.transcript_json) AS events
                FROM runs r JOIN run_transcripts a USING(run_id)
                WHERE r.session_id=? AND r.project_id=? ORDER BY r.rowid DESC""",(sid,project))]
        return result

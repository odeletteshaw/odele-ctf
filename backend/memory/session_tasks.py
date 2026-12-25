"""Trusted ordinary-session tasks. No provider, access grant or prompt in session JSON."""
from contextlib import closing
from dataclasses import asdict, dataclass, replace
import json
from typing import Callable

from .batch import projections
from .contracts import ConflictError, Node, Proposal
from .formation import Product, digest
from .inputs import Fragment, _confirmed, assemble
from .ipc import MemoryServer, Policy
from .lifecycle import write
from .repositories.base import encode
from .retrieval import Access
from .task_worker import Task, task_worker
from .switch import require_dispatch
from .working import Step

SPEC = {"kind":"memory-task"}


@dataclass(frozen=True)
class Job:
    key: str
    prompt: tuple[Fragment,...]
    access: Access
    report: Fragment | None = None
    field: str | None = None
    depends_on: tuple[str,...] = ()
    input_from: tuple[str,...] = ()

    def product(self,answer: str) -> Product:
        report = json.loads(self.report.text)
        kind = "lesson" if "guidelines" in report else "fact"
        proposal = Proposal(kind,self.field,answer,encode({"template":report["template"]}),())
        return Product(self.report.text.encode(),self.field,proposal)

    def source_value(self):
        doc = json.loads(self.report.text)
        return doc.get("guidelines",doc.get("fields",{}))[self.field]

    def prepare(self,extra=()):
        if type(self.prompt) is not tuple or not self.prompt:
            raise ConflictError("task requires attributed fragments")
        parts = self.prompt
        if self.report is not None:
            if type(self.report) is not Fragment or not self.report.origin.user_event:
                raise ConflictError("expected an original user report")
            if len(self.report.text.encode())>65536 or not self.field:
                raise ValueError("invalid source")
            # Verify the source and opt-in field before dispatch. Verify the answer again at publication.
            self.product(self.source_value()).project()
            parts += (self.report,)
        elif self.field is not None:
            raise ValueError("missing source")
        text,origins,refs = assemble(self.access.project,self.key,parts)
        if self.access.history and self.access.history!=refs:
            raise ConflictError("history differs from input sources")
        if extra:
            text,origins,refs = assemble(self.access.project,self.key,parts+extra)
        access = replace(self.access,history=refs)
        task = Task(self.key,access.query,text,access.budget.available)
        policy = Policy(Node(self.key,"report",self.depends_on),access,origins=origins,input_digest=digest(text))
        return task,policy


@dataclass(frozen=True)
class Plan:
    jobs: tuple[Job,...]
    model: str
    provider: Callable  # run_id -> trusted spawn-compatible transport
    statement: Callable  # run_id -> independent (hashed receipt, input, output) rows
    before_send: Callable | None = None
    batch_size: int = 8
    report_json: str | None = None  # typed console inputs only, persisted with launch

    control: object | None = None

    def steps(self,project: str) -> tuple[Step,...]:
        if (not isinstance(self.jobs,tuple) or not self.jobs
                or type(self.batch_size) is not int or not 1<=self.batch_size<=8 or not self.model
                or len({j.key for j in self.jobs})!=len(self.jobs)):
            raise ValueError("invalid task plan")
        steps = []
        prior = {}
        for job in self.jobs:
            for keys in (job.depends_on,job.input_from):
                if type(keys) is not tuple or len(set(keys))!=len(keys):
                    raise ValueError("expected unique, ordered dependencies")
            if not set(job.depends_on).issubset(prior) or any(
                    k not in job.depends_on or prior[k].report is None for k in job.input_from):
                raise ValueError("expected earlier dependencies and verified report inputs")
            prior[job.key] = job
            if job.access.project!=project or job.access.global_scope is not None:
                raise PermissionError("foreign access")
            task,policy = job.prepare()
            if task.budget<0:
                raise ValueError("invalid task input")
            manifest = [self.model,asdict(policy),job.field]
            if self.batch_size!=8 or job.input_from:
                manifest.append([self.batch_size,job.input_from])
            steps.append(Step(job.key,digest(manifest),job.depends_on))
        return tuple(steps)

    def execute(self,service,run,reset,cancelled):
        version,state = service.snapshot(write(),run)
        uncertain = {p.step.key for p in state.progress if p.status=="review"}
        if set(reset)!=uncertain or len(reset)!=len(uncertain):
            raise ConflictError("reconcile uncertain steps")
        for key in reset:
            version = service.advance(write(),run,version,key,"reset_reviewed")
        version,state = service.snapshot(write(),run)
        if tuple(p.step for p in state.progress)!=self.steps(service.project):
            raise ConflictError("task manifest changed")
        answers = {}
        if state.complete:
            return version,answers
        provider = self.provider(run)
        jobs = {j.key:j for j in self.jobs}
        with task_worker(provider) as submit:
            while not state.complete:
                ready = state.ready[:self.batch_size]
                if cancelled.is_set() or not ready or any(p.status=="review" for p in state.progress):
                    raise ConflictError("stopped or unresolved session")
                wave = tuple(jobs[k] for k in ready)
                tasks,policies = self._prepare_wave(service,run,version,state,jobs,wave)
                version = service.begin_wave(write(),run,version,ready)
                version,replies = self._wave(service,run,version,cancelled,provider,submit,wave,tasks,policies)
                actual,state = service.snapshot(write(),run)
                if actual!=version or any(p.status=="review" for p in state.progress):
                    raise ConflictError("checkpoint changed after publication")
                answers.update(replies)
        return version,answers

    @staticmethod
    def _prepare_wave(service,run,version,state,jobs,wave):
        # Only project a verified field, never replay raw responses or a transcript.
        keys = tuple(dict.fromkeys(k for j in wave for k in j.input_from))
        inputs = {}
        if keys:
            refs = service.history_refs(write(),run,keys,expected=version)
            artifacts = {p.step.key:p.artifact_ref for p in state.progress if p.status=="confirmed"}
            products = {k:jobs[k].product(jobs[k].source_value()) for k in keys}
            for key,data in projections(products).items():
                if data["artifact_ref"]!=artifacts[key]:
                    raise ConflictError("changed dependency product")
                text = encode(dict(source=key,field=jobs[key].field,value=data["product"]["claim"]))
                inputs[key] = _confirmed(service.project,text,refs[key])
        return tuple(zip(*(j.prepare(tuple(inputs[k] for k in j.input_from)) for j in wave)))

    def _wave(self,service,run,version,cancelled,provider,submit,jobs,tasks,policies):
        with MemoryServer(service.store,service.project,run,count_tokens=provider.count) as server:
            peer,grants = server.open_wave(write(),tuple(policies))
            pending = iter(jobs)
            def dispatch(n,limit,send):
                job = next(pending)
                budget = job.access.budget
                if cancelled.is_set() or n+budget.output+budget.margin>budget.window:
                    raise ConflictError("dispatch stopped")
                if self.before_send and self.before_send(job.key,n) is False:
                    raise ConflictError("dispatch denied")
                if cancelled.is_set():
                    raise ConflictError("dispatch stopped")
                with service.store.read(run,write()) as r:
                    require_dispatch(r.runs.db)
                if self.control is None:
                    result = send(self.model,n,limit)
                else:
                    result = self.control.dispatch(service,run,job.key,n,min(limit,budget.output),send)
                if provider.count(result["answer"])>budget.output:
                    raise ConflictError("output exceeds budget")
                return result
            with closing(peer):
                rows = submit(peer,grants,tasks,dispatch,server=server)
            if self.control is not None:
                self.control.observe(service,run,rows)
            answers = {j.key:row[0] for j,row in zip(jobs,rows,strict=True)}
            products = {j.key:j.product(answers[j.key]) for j in jobs if j.report is not None}
            charges = tuple(tuple(row) for row in self.statement(run))
            if cancelled.is_set():
                raise ConflictError("session stopped")
            version = server.publish_results(write(),tuple(g.attempt for g in grants),version,
                                             products=products,charges=charges)
        return version,answers

"""Host-only P1.1 lifecycle. No model, worker, or external action is replayed."""
from dataclasses import asdict, dataclass
from uuid import uuid4

from .contracts import ConflictError, Request, Start, Write
from .repositories.runs import Runs
from .lineage import link_confirmation
from .formation import Product, proof, verify_event, transfer_products, discard_products
from .longterm import _claim
from .transaction import Store
from .switch import require_dispatch
from .working import Progress, Step, WorkingState


@dataclass(frozen=True, slots=True)
class RunInfo:
    run_id: str
    session_id: int
    parent_run_id: str | None
    mode: str
    status: str
    version: int
    input_revision: str


@dataclass(frozen=True, slots=True)
class RunService:
    store: Store
    project: str

    def history(self, req: Request, session_id: int | None = None, *,
                running_only: bool = False) -> tuple[RunInfo, ...]:
        with self.store.read(self.project, req) as repos:
            return tuple(RunInfo(r["run_id"], r["session_id"], r["parent_run_id"],
                                 r["mode"], r["status"], r["version"], r["input_revision"])
                         for r in repos.runs.history(session_id, running_only=running_only))

    def start(self, req: Write, start: Start, steps: tuple[Step, ...], *,
              goal_ref: str, constraint_refs: tuple[str, ...] = (),
              invalid_steps: tuple[str, ...] = ()) -> str:
        """Create the run and first checkpoint atomically. Supply a fresh input manifest."""
        if start.project_id != self.project:
            raise PermissionError("wrong project")
        state = WorkingState(goal_ref, tuple(Progress(s) for s in steps), constraint_refs)
        if start.mode != "new" and not start.parent_run_id:
            raise ValueError("missing parent run")
        if not steps or not start.input_revision:
            raise ValueError("missing input manifest")
        if start.mode != "resume" and invalid_steps:
            raise ValueError("unexpected invalidations")
        payload = {"start": asdict(start), "manifest": state.dump(), "invalid": invalid_steps}

        def create(repos):
            return self.create_in(repos, start, state, invalid_steps)

        return self.store.write(self.project, req, "start_run", payload, create,
                                create_scope="project").result_ref

    def create_in(self, repos, start: Start, state: WorkingState, invalid_steps=()) -> str:
        """Shared implementation for a host transition inside a single Store.write."""
        if start.project_id!=self.project or repos.runs.scope!=self.project or not state.progress:
            raise ConflictError("invalid run boundary")
        goal_ref = state.goal_ref
        steps = tuple(p.step for p in state.progress)
        constraint_refs = state.constraint_refs
        db = repos.runs.db
        history = repos.runs.history(start.session_id)
        if any(row["status"] == "running" for row in history):
            raise ConflictError("session already running")
        if db.execute("SELECT 1 FROM runs WHERE session_id=? AND project_id<>?",
                      (start.session_id, self.project)).fetchone():
            raise PermissionError("session belongs to another project")
        if start.mode == "new" and history:
            raise ConflictError("existing session requires resume or retry")
        inherited = {}
        initial = state
        if start.parent_run_id:
            if not history or history[-1]["run_id"] != start.parent_run_id:
                raise ConflictError("parent is not the latest run")
            if start.mode == "resume":
                parent = Runs(db, start.parent_run_id, repos.runs.operation)
                version, previous = parent.load_working()
                if version != start.parent_version or previous.goal_ref != goal_ref:
                    raise ConflictError("checkpoint or goal changed")
                if constraint_refs:
                    raise ValueError("resume inherits constraints")
                inherited = parent.confirmations(parent.checkpoint().through_seq)
                initial = previous.resume(steps, invalid_steps)
                if (history[-1]["input_revision"] != start.input_revision
                        and not invalid_steps and
                        tuple(p.step for p in previous.progress) == steps):
                    # Global change without item-level attribution.
                    initial = previous.resume(steps, tuple(p.step.key for p in previous.progress))
        carried = {}
        if start.parent_run_id:
            if start.mode=="resume" and history[-1]["status"]=="interrupted":
                initial,carried = transfer_products(parent,initial)
            discard_products(db,start.parent_run_id)
        run_id = uuid4().hex
        db.execute("INSERT INTO memory_scopes(scope_id,kind) VALUES(?,'run')", (run_id,))
        run = Runs(db, run_id, repos.runs.operation)
        run.start(start)
        event = run.stage(start.mode, "host", {"parent": start.parent_run_id})
        # Carry provenance, not transcript text. Later revocations must reach
        # runs which had already resumed before the correction arrived.
        copies = {}
        for progress in initial.progress:
            if progress.status == "confirmed":
                key = progress.step.key
                if key not in inherited:
                    raise ConflictError("missing origin for confirmed progress")
                copy_id = run.stage("confirm", "host", carried.get(key,{"key": key}))
                copies[copy_id] = inherited[key][0]
        run.publish(0, (event, *copies), initial.dump())
        for copy_id, original in copies.items():
            db.execute("""INSERT INTO context_dependencies(consumer_id,provider_id,kind)
                SELECT object_id,?,'derived_from' FROM memory_events WHERE run_id=? AND event_id=?""",
                (original, run_id, copy_id))
        return run_id

    def history_ref(self,req: Request,run_id: str,key: str) -> str:
        """Only the host can select a confirmed artifact for a subsequent request."""
        return self.history_refs(req,run_id,(key,))[key]

    def history_refs(self,req: Request,run_id: str,keys: tuple[str,...],*,expected=None) -> dict[str,str]:
        """Resolve a whole wave's input handles against the same checkpoint."""
        with self.store.read(run_id,req) as repos:
            run = repos.runs
            if run.lookup(self.project)["status"] not in ("running","completed"):
                raise ConflictError("history unavailable")
            version,state = run.load_working()
            if expected is not None and version!=expected:
                raise ConflictError("stale input checkpoint")
            done = {p.step.key for p in state.progress if p.status=="confirmed"}
            refs = run.confirmations(run.checkpoint().through_seq)
            if any(k not in done or k not in refs or refs[k][1]!="active" for k in keys):
                raise ConflictError("unconfirmed history")
            return {k:refs[k][0] for k in keys}

    def published_version(self, req: Request, run_id: str, wave_id: str) -> int | None:
        """Recover a committed result checkpoint after a lost reply. Never repeat model calls."""
        with self.store.read(run_id,req) as repos:
            repos.runs.lookup(self.project)
            row = repos.runs.db.execute("""SELECT c.version FROM checkpoints c
                JOIN memory_events e ON e.run_id=c.run_id AND e.publish_seq=c.through_seq
                WHERE c.run_id=? AND e.wave_id=? AND e.actor='host' AND e.kind='confirm'""",
                (run_id,wave_id)).fetchone()
            return row[0] if row else None

    def snapshot(self, req: Request, run_id: str, version: int | None = None) -> tuple[int, WorkingState]:
        with self.store.read(run_id, req) as repos:
            repos.runs.lookup(self.project)
            return repos.runs.load_working(version)

    def begin_wave(self,req: Write,run_id: str,expected: int,keys: tuple[str,...]) -> int:
        """Mark the whole dispatch set uncertain in one durable checkpoint."""
        def begin(repos):
            require_dispatch(repos.runs.db)
            run = repos.runs
            run.lookup(self.project)
            run._running()
            version,state = run.load_working()
            if version!=expected or not keys or not set(keys)<=set(state.ready) or any(
                    p.status in ("started","review") for p in state.progress):
                raise ConflictError("batch no longer ready")
            events = []
            for key in keys:
                state = state.change(key,"begin")
                events.append(run.stage("begin","host",dict(key=key,artifact_ref=None)))
            return run.publish(expected,tuple(events),state.dump())
        payload = dict(project=self.project,expected=expected,keys=keys)
        return int(self.store.write(run_id,req,"begin_wave",payload,begin).result_ref)

    def advance(self, req: Write, run_id: str, expected: int, key: str,
                action: str, artifact_ref: str | None = None, *, product: Product | None = None) -> int:
        projection = None
        if product is not None:
            if action!="confirm" or artifact_ref is not None:
                raise ValueError("product requires a dedicated confirmation")
            projection = product.project()
            artifact_ref = proof(projection["group"],_claim(product.proposed))
        payload = dict(project=self.project, expected=expected, key=key,
                       action=action, artifact=artifact_ref)

        if product:
            payload["proposal_event"] = product.event_id

        def change(repos):
            require_dispatch(repos.runs.db)
            run = repos.runs
            run.lookup(self.project)
            run._running()
            version, state = run.load_working()
            if version != expected:
                raise ConflictError("stale progress")
            updated = state.change(key, action, artifact_ref)
            if action=="invalidate":
                prior = run.confirmations(run.checkpoint().through_seq).get(key)
                if prior and prior[1]=="active":
                    repos.items._transition(prior[0],"active","suspended","step_invalidated")
                    repos.items._invalidate_dependents(prior[0])
            data = {"key": key, "artifact_ref": artifact_ref}
            if projection:
                data["product"] = projection
                if product.event_id is not None:
                    verify_event(run.db,run_id,product.event_id,_claim(product.proposed))
                    data["proposal_event"] = product.event_id
            event = run.stage(action, "host", data)
            result = run.publish(expected, (event,), updated.dump())
            if action=="confirm":
                step = next(p.step for p in updated.progress if p.step.key==key)
                attempt = link_confirmation(run,event,key,step,data.get("proposal_event"))
                if attempt:
                    from .calls import bind_result
                    bind_result(run.db,run_id,event,attempt)
            return result

        return int(self.store.write(run_id, req, "advance", payload, change).result_ref)

    def finish(self, req: Write, run_id: str, expected: int, status: str,
               *, transcript: list[dict] | None = None) -> int:
        """Host supplies a display-only transcript, never read into working state."""
        def close(repos):
            run = repos.runs
            run.lookup(self.project)
            cp = run.checkpoint()
            if not cp or cp.version != expected:
                raise ConflictError("stale final checkpoint")
            if status == "completed" and not run.load_working()[1].complete:
                raise ConflictError("unconfirmed work remains")
            if transcript is not None:
                run.archive(transcript)
            run.close(status)
            return str(expected)

        payload = dict(project=self.project, expected=expected, status=status, transcript=transcript)
        return int(self.store.write(run_id, req, "close_run", payload, close).result_ref)

    def recover_orphans(self, req: Write, orphan_ids: tuple[str, ...]) -> int:
        """Only after the host verifies these exact workers are gone. No blanket reset."""
        def recover(repos):
            count = 0
            for run_id in sorted(set(orphan_ids)):
                run = Runs(repos.runs.db, run_id, req.operation_id)
                if run.lookup(self.project)["status"] == "running":
                    run.close("interrupted")
                    count += 1
            return str(count)

        return int(self.store.write(self.project, req, "recover_orphans",
                                    {"ids": sorted(set(orphan_ids))}, recover).result_ref)

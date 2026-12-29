"""Host-owned, single-run worker channel. Only registered node operations cross it."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
import json
import logging
import secrets
import socket
import sqlite3
import threading
from uuid import uuid4

from . import batch, billing, calls
from .context import byte_estimate
from .contracts import ConflictError, Node, Proposal, Query, Request, Write
from .database import now_ms, remaining, transaction
from .repositories.base import encode
from .retrieval import Access, Retrieval
from .switch import recovery, require_dispatch
from .transaction import Store
from .inputs import Origin, verify as verify_input
from .lineage import attempt_inputs, check_output, link_event, roots
from .longterm import _claim
from .formation import allowed as check_content, digest
from .wire import BusyError, Channel, ERRORS, Grant, VERSION, context, recall

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Policy:
    node: Node
    access: Access
    # Allowed sanitized observation kinds and their permitted fields.
    fields: tuple[tuple[str, tuple[str, ...]], ...] = ()
    propose: bool = False
    input_digest: str | None = None
    origins: tuple[Origin,...] = ()

    def bind_fresh(self,text):
        """Trusted ingress only. Never use this for model output or stored history."""
        if self.access.history or self.node.depends_on:
            raise ConflictError("derived input requires provenance")
        return replace(self,input_digest=digest(text))

    def bind_derived(self,text,sources):
        """Bind the entire assembled input to every contributing host confirmation."""
        if not sources or tuple(sources)!=self.access.history:
            raise ConflictError("unbound derived input")
        return replace(self,input_digest=digest(text))


class MemoryServer:
    """One server per run wave. The parent retains the database and grants."""
    def __init__(self, store: Store, project: str, run_id: str, *, workers=4, limit=32, poll=0.1, count_tokens=byte_estimate):
        if workers < 1 or limit < 1 or poll <= 0:
            raise ValueError("bad channel limits")
        self.store, self.project, self.run_id = store, project, run_id
        self.poll = poll
        self.count_tokens = count_tokens
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="memory-rpc")
        self._slots = threading.BoundedSemaphore(limit)
        self._stop = threading.Event()
        self._views = {}
        self._expiry = {}
        self._inputs = {}
        self._policies = {}
        self._tokens = {}
        self._threads = []
        self._channel = None
        self._issued = False

    def open_wave(self, req: Write, policies: tuple[Policy, ...]):
        """Call before spawning. Returns (worker socket, grants), never a DB object."""
        if self._issued or not policies or self._stop.is_set():
            raise ValueError("expected one nonempty wave per server")
        if len({p.node.node_id for p in policies}) != len(policies):
            raise ValueError("duplicate nodes")
        if any(p.access.project != self.project for p in policies):
            raise PermissionError("foreign policy")
        if len({p.access.global_scope for p in policies}) != 1:
            raise ValueError("inconsistent global scope")
        self._issued = True
        wave = uuid4().hex
        grants = []

        def register(r):
            db = r.runs.db
            run = r.runs.lookup(self.project)
            if run["status"] != "running":
                raise ConflictError("closed run")
            if db.execute("SELECT 1 FROM node_attempts WHERE run_id=? AND status='running'",
                          (self.run_id,)).fetchone():
                raise ConflictError("active wave")
            strict = db.execute("""SELECT 1 FROM sessions WHERE id=? AND json_valid(spec)
                AND json_extract(spec,'$.kind')='memory-task'""",(run["session_id"],)).fetchone()
            if strict:
                _,working = r.runs.load_working()
                started = {p.step.key:p.step.depends_on for p in working.progress if p.status=="started"}
                if started!={p.node.node_id:p.node.depends_on for p in policies}:
                    raise ConflictError("wave differs from checkpoint")
                confirmations = r.runs.confirmations(r.runs.checkpoint().through_seq)
                completed = {p.step.key for p in working.progress if p.status=="confirmed"
                             and confirmations.get(p.step.key,(None,None))[1]=="active"}
            else:
                completed = {x[0] for x in db.execute("""SELECT node_id FROM node_attempts
                    WHERE run_id=? AND status='completed'""", (self.run_id,))}
            for policy in policies:
                if strict and (not policy.origins or not policy.input_digest):
                    raise ConflictError("missing session input provenance")
                node = policy.node
                if not node.node_id or not node.role or not completed.issuperset(node.depends_on):
                    raise ConflictError("unmet dependencies or invalid node")
                attempt = uuid4().hex
                db.execute("INSERT INTO node_attempts VALUES(?,?,?,?,?,?,'running')",
                           (attempt, self.run_id, wave, node.node_id, node.role, encode(node.depends_on)))
                access = replace(policy.access, attempt=attempt)
                view = Retrieval.in_transaction(self.store, access, db, self.count_tokens)
                dependencies = set(access.history)
                for key in node.depends_on:
                    if strict:
                        dependencies.add(confirmations[key][0])
                        continue
                    parent = db.execute("""SELECT attempt_id FROM node_attempts WHERE run_id=?
                        AND node_id=? AND status='completed' ORDER BY rowid DESC LIMIT 1""",
                        (self.run_id,key)).fetchone()[0]
                    dependencies.update(attempt_inputs(db,self.run_id,parent))
                self._inputs[attempt] = dependencies
                view.history.update(roots(db,dependencies))
                grant = Grant(node.node_id, attempt, secrets.token_urlsafe(32), view.snapshot)
                self._views[attempt] = view
                dates = db.execute("""SELECT valid_until_ms,review_due_ms FROM memory_revisions
                    WHERE revision_id IN (SELECT value FROM json_each(?))""", (encode(sorted(view.visible)),))
                self._expiry[attempt] = min((ms for row in dates for ms in row if ms is not None), default=None)
                self._policies[attempt] = policy
                self._tokens[attempt] = grant.token
                grants.append(grant)
            return wave

        result = self.store.write(self.run_id, req, "ipc.open", {"policies":[asdict(p) for p in policies]}, register)
        if result.replayed:
            raise ConflictError("wave already issued; capabilities are not replayable")
        self.wave_id = wave
        host, peer = socket.socketpair()
        self._channel = Channel(host)
        for fn in (self._serve, self._watch):
            t = threading.Thread(target=fn, name="memory-"+fn.__name__, daemon=True)
            self._threads.append(t)
            t.start()
        return peer, tuple(grants)

    def check_tasks(self,grants,tasks):
        if len(grants)!=len(self._policies) or {g.attempt for g in grants}!=self._policies.keys():
            raise ConflictError("incomplete task batch")
        with self.store.read(self.run_id,Request("task-input",now_ms()+5000)) as r:
            for grant,task in zip(grants,tasks,strict=True):
                policy = self._policies.get(grant.attempt)
                if (not policy or grant.token!=self._tokens[grant.attempt]
                        or task.node!=policy.node.node_id or task.query!=policy.access.query
                        or policy.input_digest!=digest(task.prompt)):
                    raise ConflictError("unregistered or changed task input")
                view = self._views[grant.attempt]
                view.check_binding(r.runs.db)
                if policy.origins:
                    if verify_input(task.prompt,policy.origins)!=policy.access.history:
                        raise ConflictError("unbound task history")
                else:
                    # Legacy offline transports have no explicit user ingress.
                    check_output(r.runs.db,self.project,task.prompt,view.history)

    def _send(self, msg):
        self._channel.send({"v": VERSION, **msg}, now_ms()+1000)

    def _serve(self):
        try:
            while not self._stop.is_set():
                msg = self._channel.receive()
                envelope = {k: msg[k] for k in ("request","nonce","attempt")}
                if not all(isinstance(v,str) and 0 < len(v) <= 128 for v in envelope.values()):
                    raise ValueError("bad identity")
                attempt = msg["attempt"]
                token = msg.get("token")
                if (attempt not in self._tokens or not isinstance(token, str) or not token.isascii()
                        or not secrets.compare_digest(token, self._tokens[attempt])):
                    self._send(dict(envelope, error="PermissionError"))
                elif not self._slots.acquire(blocking=False):
                    self._send(dict(envelope, error="BusyError"))
                else:
                    self._pool.submit(self._respond, msg, envelope)
        except (OSError, KeyError, TypeError, ValueError):
            pass
        finally:
            self._stop.set()
            self._channel.close()

    def _respond(self, msg, envelope):
        try:
            try:
                result = self._handle(msg)
                # A reply can spend time waiting for other work. Revalidate
                # against a fresh transaction even if the watcher has not fired.
                self._check_reply(msg, result)
                response = dict(envelope, result=result)
            except (KeyError, TypeError, AttributeError, ValueError):
                response = dict(envelope, error="ValueError")
            except Exception as exc:
                name = type(exc).__name__
                if name not in ERRORS:
                    log.exception("Unexpected memory handler failure")
                    name = "RuntimeError"
                response = dict(envelope, error=name)
            try:
                self._send(response)
            except ValueError:
                self._send(dict(envelope, error="ValueError"))
        except (OSError, ValueError):
            self._channel.close()
        finally:
            self._slots.release()

    def _check_reply(self, msg, result):
        req = Request(msg["request"], msg["deadline"])
        remaining(req.deadline_ms)
        view = self._views[msg["attempt"]]
        method = msg["method"]
        if method == "recall" and result["status"] == "ok":
            kw = tuple(msg["args"].get("keywords", ()))
            if tuple(m.entry for m in view._read(req, kw)) != recall(result).entries:
                raise ConflictError("recall changed")
        elif method == "assemble" or (method in ("validate","revalidate") and result == "send"):
            value = context(result if method == "assemble" else msg["args"])
            if view.validate_context(req, value) != ("pause" if value.missing_required else "send"):
                raise ConflictError("context changed")

    def _handle(self, msg):
        attempt, args = msg["attempt"], msg["args"]
        method = msg["method"]
        if type(msg["deadline"]) is not int or not isinstance(args, dict):
            raise ValueError("invalid message")
        req = Request(msg["request"], min(now_ms()+30000, msg["deadline"]))
        remaining(req.deadline_ms)
        view = self._views[attempt]
        if method == "recall":
            query = Query(args["purpose"], args["stage"], tuple(args["condition_refs"]), tuple(args["keywords"]))
            return asdict(view.recall(req, query))
        if method == "assemble":
            return asdict(view.assemble(req, recall(args["recall"]), args["available"]))
        if method in ("validate","revalidate"):
            value = context(args)
            with self.store.read(self.run_id,req) as r:
                require_dispatch(r.runs.db)
            status = view.validate_context(req, value)
            if method=="validate" and status == "send" and (value.revision_ids or "dispatch" in args):
                self._record_validation(req, view, value,args.get("dispatch"))
            return status
        if method not in ("observe","propose","feedback"):
            raise PermissionError("not a node method")
        op = msg.get("operation")
        if not isinstance(op, str) or not 0 < len(op) <= 128:
            raise ValueError("missing operation ID")
        write = Write(req.request_id, req.deadline_ms, op)
        def apply(r):
            if method == "propose" and recovery(r.runs.db):
                raise PermissionError("proposals suspended during recovery")
            view.check_binding(r.runs.db)
            return self._stage(r, attempt, method, args)
        if self._expiry[attempt] is not None and now_ms() >= self._expiry[attempt]:
            raise ConflictError("expired access")
        with self.store.read(self.run_id, req) as r:
            view.check_binding(r.runs.db)
        return self.store.write(self.run_id, write, "node."+method,
                                {"attempt":attempt, "args":args}, apply).result_ref

    def _record_validation(self, req, view, value,plan=None):
        # Validation does not mean that a model consumed the content. Do not
        # attribute prompt cost or task success at this stage.
        candidates = [m.entry.revision_id for m in view._read(req)] if plan else []
        with transaction(self.store.path, req.deadline_ms, write=True) as db:
            require_dispatch(db)
            view.check_binding(db)
            roots(db,self._inputs[value.attempt_id])
            roots(db,value.revision_ids)
            key,costs = value.attempt_id+":"+req.request_id,{}
            if plan is not None:
                expected = self._policies[value.attempt_id].input_digest
                if expected is not None and plan.get("input_digest")!=expected:
                    raise ConflictError("dispatch input changed")
                key,costs = calls.prepare(db,self.run_id,view,value,plan,candidates)
            for rid in value.revision_ids:
                read_id = uuid4().hex
                db.execute("""INSERT INTO memory_reads VALUES(?,?,?,?,?,'validated','context',?)
                    ON CONFLICT(request_id,revision_id,stage) DO NOTHING""",
                    (read_id, self.run_id, value.attempt_id, key,rid,costs.get(rid,0)))

    def _stage(self, r, attempt, method, args):
        db = r.runs.db
        policy = self._policies[attempt]
        if method == "feedback":
            kind, target = args["target_kind"], args["target_id"]
            if args["kind"] not in ("helpful","irrelevant","incorrect","missing","verified"):
                raise ValueError("unknown feedback")
            if kind == "run":
                if target != self.run_id:
                    raise PermissionError("foreign run")
            elif kind in ("read","request"):
                column = "read_id" if kind == "read" else "request_id"
                if kind == "request":
                    target = attempt + ":" + target
                if not db.execute(f"SELECT 1 FROM memory_reads WHERE attempt_id=? AND {column}=?",
                                  (attempt, target)).fetchone() and not (
                        kind=="request" and calls.installed(db) and db.execute(
                            "SELECT 1 FROM memory_calls WHERE request_id=? AND attempt_id=?",(target,attempt)).fetchone()):
                    raise PermissionError("foreign feedback")
            else:
                raise ValueError("invalid feedback")
            ref = args["evidence_ref"]
            sources = [ref] if ref is not None else []
        elif method == "observe":
            allowed = dict(policy.fields).get(args["kind"])
            data = args["data"]
            if (not allowed or not isinstance(data,dict) or not data or not set(data) <= set(allowed)
                    or any(type(v) not in (str,int,bool) for v in data.values())):
                raise PermissionError("not permitted")
            check_content(args["kind"],*data,*data.values())
            sources = args["sources"]
        else:
            if not policy.propose:
                raise PermissionError("not permitted")
            proposal = Proposal(**args)
            _claim(proposal)
            sources = proposal.source_refs + proposal.counter_refs
            if not proposal.source_refs:
                raise ValueError("missing sources")
        if not isinstance(sources,list):
            raise ValueError("bad sources")
        for source in sources:
            if not db.execute("""SELECT 1 FROM memory_events WHERE run_id=? AND event_id=?
                AND attempt_id=? AND kind='observe'""", (self.run_id,source,attempt)).fetchone():
                raise PermissionError("foreign observation")
        if method == "feedback":
            fid = uuid4().hex
            db.execute("INSERT INTO memory_feedback VALUES(?,?,?,?,?,?,?,?,?)",
                       (fid,self.run_id,kind,target,args["kind"],attempt,ref,r.runs.operation,now_ms()))
            return fid
        eid = r.runs.stage(method, attempt, args)
        db.execute("UPDATE memory_events SET attempt_id=?,wave_id=? WHERE run_id=? AND event_id=?",
                   (attempt,self.wave_id,self.run_id,eid))
        return eid

    def _watch(self):
        live = set(self._views)
        while live and not self._stop.wait(self.poll):
            expired = set()
            try:
                with self.store.read(self.run_id, Request("watch",now_ms()+1000)) as r:
                    for attempt in live:
                        try:
                            self._views[attempt].check_binding(r.runs.db)
                            expiry = self._expiry[attempt]
                            if expiry is not None and now_ms() >= expiry:
                                expired.add(attempt)
                        except (PermissionError, ConflictError):
                            expired.add(attempt)
            except (OSError, sqlite3.Error):
                continue
            for attempt in expired:
                try:
                    self._send(dict(type="invalidate",attempt=attempt))
                except (ValueError,OSError):
                    self._channel.close()
                    return
            live -= expired

    def finish_wave(self, req: Write, completed: tuple[str,...]) -> None:
        """Seal without publishing any node payload."""
        self._seal(req, completed, (), None)

    def commit_wave(self, req: Write, completed: tuple[str,...],
                    event_ids: tuple[str,...], expected_version: int) -> int:
        """Publish explicit host-selected events; proposals remain unverified run data."""
        if not event_ids or len(set(event_ids)) != len(event_ids) or expected_version < 1:
            raise ValueError("invalid publication")
        return int(self._seal(req, completed, event_ids, expected_version).result_ref)

    def publish_results(self, req: Write, completed: tuple[str,...], expected_version: int,
                        *, products=None, revisions=None, event_ids=(), charges=None) -> int:
        """Commit all model returns, optional checked products and call bindings together."""
        if not completed or type(expected_version) is not int or expected_version<1:
            raise ConflictError("invalid batch")
        charges = batch.statement(charges)
        if charges is not None:
            billing.record_run(self.store,self.project,self.run_id,
                Write(uuid4().hex,req.deadline_ms,"statement:"+digest([self.run_id,req.operation_id])),charges)
        results = (batch.projections(products or {}),dict(revisions or {}),charges)
        return int(self._seal(req,completed,event_ids,expected_version,results).result_ref)

    def _seal(self, req, completed, event_ids, expected, results=None):
        if not set(completed) <= self._policies.keys():
            raise PermissionError("unknown attempt")
        if len(set(completed))!=len(completed) or len(set(event_ids))!=len(event_ids):
            raise ConflictError("duplicate completion")
        completed = tuple(sorted(completed))
        event_ids = tuple(sorted(event_ids))
        def finish(r):
            db = r.runs.db
            if results is not None:
                require_dispatch(db)
            r.runs._running()
            members = {row[0]:row[1] for row in db.execute("""SELECT node_id,attempt_id FROM node_attempts
                WHERE run_id=? AND wave_id=? AND status='running'""",(self.run_id,self.wave_id))}
            if not members or set(members.values())!=self._views.keys():
                raise ConflictError("closed or changed wave")
            if completed and set(completed)!=set(members.values()):
                raise ConflictError("incomplete wave")
            if completed and len(members)>1 and results is None:
                _,state = r.runs.load_working()
                if any(p.step.key in members for p in state.progress):
                    raise ConflictError("use atomic step publication")
            inputs = {}
            for attempt in completed:
                self._views[attempt].check_binding(db)
                if calls.installed(db) and db.execute("""SELECT 1 FROM memory_calls WHERE attempt_id=?
                    AND outcome!='returned'""",(attempt,)).fetchone():
                    raise ConflictError("unconfirmed model result")
                validated = attempt_inputs(db,self.run_id,attempt)
                if not self._views[attempt].history.issubset(validated):
                    raise ConflictError("unvalidated inherited input")
                inputs[attempt] = self._inputs[attempt] | validated
                roots(db,inputs[attempt])
                if inputs[attempt]:
                    artifact = r.runs.create_object("artifact","attempt:"+attempt)
                    db.executemany("INSERT INTO context_dependencies VALUES(?,?,'derived_from')",
                                   [(artifact,oid) for oid in sorted(inputs[attempt])])
            observations = {}
            if event_ids:
                version, state = r.runs.load_working()
                if version != expected:
                    raise ConflictError("stale checkpoint")
                rows = db.execute("""SELECT e.event_id,e.attempt_id,e.kind,e.sanitized_json
                    FROM memory_events e JOIN node_attempts n ON e.attempt_id=n.attempt_id
                    WHERE e.run_id=? AND e.wave_id=? AND e.publish_seq IS NULL
                    AND e.event_id IN (SELECT value FROM json_each(?))
                    ORDER BY n.node_id,e.rowid""", (self.run_id,self.wave_id,encode(event_ids))).fetchall()
                if len(rows) != len(event_ids):
                    raise ConflictError("missing or already published observation")
                for row in rows:
                    if row["attempt_id"] not in completed:
                        raise PermissionError("incomplete attempt")
                    payload = json.loads(row["sanitized_json"])
                    refs = (payload["sources"] if row["kind"]=="observe"
                            else payload["source_refs"] + payload["counter_refs"])
                    if not set(refs).issubset(event_ids):
                        raise ConflictError("missing observation reference")
                observations = {row["event_id"]:row["attempt_id"] for row in rows}
                if results is None:
                    result = r.runs.publish(version,tuple(observations),state.dump())
            for attempt in self._views:
                status = "completed" if attempt in completed else "cancelled"
                cur = db.execute("""UPDATE node_attempts SET status=? WHERE attempt_id=?
                    AND run_id=? AND wave_id=? AND status='running'""",
                    (status,attempt,self.run_id,self.wave_id))
                if not cur.rowcount:
                    raise ConflictError("already sealed")
            if results is not None:
                result = batch.publish(r.runs,self.wave_id,expected,members,*results,observations)
            for event,attempt in observations.items():
                link_event(db,self.run_id,event,inputs[attempt])
            return result if event_ids or results is not None else None
        payload = dict(wave=self.wave_id,completed=completed,events=event_ids,expected=expected)
        if results is not None:
            payload["results"] = results if results[2] is not None else results[:2]
        return self.store.write(self.run_id,req,"ipc.finish",payload,finish)

    def close(self):
        self._stop.set()
        if self._channel:
            self._channel.close()
        for t in self._threads:
            t.join(timeout=2)
        self._pool.shutdown(wait=True,cancel_futures=True)
        if self._channel is not None and self._views:
            def cancel(r):
                r.runs.db.execute("""UPDATE node_attempts SET status='cancelled'
                    WHERE run_id=? AND wave_id=? AND status='running'""", (self.run_id,self.wave_id))
            self.store.write(self.run_id,Write(uuid4().hex,now_ms()+5000,uuid4().hex),
                             "ipc.cancel",{"wave":self.wave_id},cancel)
            self._views.clear()

    def __enter__(self):
        return self

    def __exit__(self,*args):
        self.close()

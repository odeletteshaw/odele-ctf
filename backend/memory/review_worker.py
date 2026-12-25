"""Tool-free preference review. The parent alone owns the store and checkpoints."""
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from hashlib import sha256
import multiprocessing as mp
import time
from uuid import uuid4

from .client import MemoryClient
from .calls import acknowledge
from .context import Budget, byte_estimate
from .contracts import ConflictError, Node, Query, Request, Start, Write
from .database import now_ms
from .ipc import MemoryServer, Policy
from .repositories.base import encode
from .retrieval import Access
from .runtime import RunService
from .transaction import Store
from .working import Step

QUERY = Query("preferences", "review", ())
BUDGET = Budget(2048, 128, 256, 128)
GOAL = "preference-review-v1"


def read():
    return Request(uuid4().hex, now_ms()+5000)


def write():
    return Write(uuid4().hex, now_ms()+5000, uuid4().hex)


def worker(peer, grants, revisions, transport, results, cancelled):
    """Transport is supplied by trusted code only, never deserialized from session state."""
    with closing(results), MemoryClient(peer, grants) as client:
        def review(key):
            node = client.bind(key)
            hits = node.recall(read(), QUERY)
            value = node.assemble(read(), hits, BUDGET.available)
            if value.revision_ids!=(revisions[key],) or not value.rendered:
                raise ConflictError("preference unavailable")
            base = "Check this display preference for clarity. Reply yes or no."
            prompt = base+"\n"+value.rendered
            # Wait for transport capacity before the last validity check.
            send = transport.prepare(key)
            dispatch = read()
            plan = dict(base=byte_estimate(base),prompt=byte_estimate(prompt),
                        candidates=[e.revision_id for e in hits.entries])
            if cancelled.is_set() or node.validate_context(dispatch,value,dispatch=plan)!="send":
                raise ConflictError("preference changed")
            ok = send(prompt) is True
            valid = node.validate_context(read(),value,after=True)=="send" and not cancelled.is_set()
            return key,dispatch.request_id,("discarded" if not valid else "returned" if ok else "failed")

        with ThreadPoolExecutor(max_workers=min(8,len(grants))) as pool:
            futures = [pool.submit(review,g.node) for g in grants]
            for future in as_completed(futures):
                try:
                    key = future.result()
                except Exception:
                    results.send(None)
                else:
                    results.send(key)


def wave(service, run, version, revisions, transport, timeout, cancelled):
    keys = tuple(revisions)
    from backend.worker import worker_main
    ctx = mp.get_context("spawn")
    policies = tuple(Policy(Node(k,"reviewer"),Access(service.project,"host",QUERY,BUDGET,
                                                     preferences=(k,))) for k in keys)
    for key in keys:
        version = service.advance(write(),run,version,key,"begin")
    with MemoryServer(service.store,service.project,run) as server:
        peer, grants = server.open_wave(write(),policies)
        parent, child = ctx.Pipe(False)
        with closing(parent), closing(child), closing(peer):
            proc = ctx.Process(target=worker_main,args=({},None,None),
                               kwargs={"preference_review":(peer,grants,revisions,transport,child,cancelled)},daemon=True)
            proc.start()
            peer.close()
            child.close()
            deadline = time.monotonic()+timeout
            remaining = set(keys)
            try:
                for _ in keys:
                    while not parent.poll(0.05):
                        if cancelled.is_set():
                            raise ConflictError("review cancelled")
                        if time.monotonic()>=deadline:
                            raise TimeoutError("review timed out")
                    try:
                        result = parent.recv()
                    except EOFError:
                        raise ConflictError("worker exited before confirmation") from None
                    if result is None:
                        continue
                    key,nonce,outcome = result
                    if key not in remaining:
                        raise ConflictError("unexpected worker confirmation")
                    grant = next(g for g in grants if g.node==key)
                    acknowledge(server,grant,nonce,{"model":"boolean-review"},outcome,None)
                    if outcome=="returned":
                        remaining.remove(key)
                proc.join(max(0,deadline-time.monotonic()))
                if cancelled.is_set() or proc.is_alive():
                    raise ConflictError("review interrupted")
                if proc.exitcode!=0 or remaining:
                    raise ConflictError("incomplete preference review")
                return server.publish_results(write(),tuple(g.attempt for g in grants),version,
                                              revisions=revisions)
            finally:
                if proc.is_alive():
                    proc.kill()
                proc.join()
                proc.close()


def run_review(path,project,session_id,keys,transport,*,cancelled,action="new",reset=(),timeout=30,confirmed_orphan=None):
    """Resume only after the host explicitly reconciles the listed uncertain steps."""
    keys,reset = tuple(keys),tuple(reset)
    if len(set(reset))!=len(reset) or not keys or len(set(keys))!=len(keys) or timeout<=0:
        raise ValueError("invalid review")
    service = RunService(Store(path),project)
    history = service.history(read(),session_id)
    previous = history[-1] if history else None
    if action!="new" and not previous:
        raise ConflictError("no prior review")
    if previous:
        _,old = service.snapshot(read(),previous.run_id)
        if old.goal_ref!=GOAL:
            raise ConflictError("unrelated session history")
    if confirmed_orphan is not None:
        if (action not in ("resume","retry") or previous is None or previous.status!="running"
                or previous.run_id!=confirmed_orphan):
            raise ConflictError("unexpected orphan")
        service.recover_orphans(write(),(confirmed_orphan,))
    elif previous and previous.status=="running":
        raise ConflictError("verify the prior worker has stopped")
    with service.store.read(project,read()) as r:
        steps = []
        for key in keys:
            row = r.items.db.execute("""SELECT i.head_revision_id FROM memory_items i
                JOIN memory_objects o ON o.object_id=i.head_revision_id
                WHERE i.scope_id=? AND i.logical_key=? AND i.kind='preference'
                AND i.variant_key='' AND o.state='active'""",(project,key)).fetchone()
            if not row:
                raise ConflictError("missing preference")
            steps.append(Step(key,row[0]))
    revision = sha256(encode([(s.key,s.revision) for s in steps]).encode()).hexdigest()
    if action=="resume":
        if tuple(p.step.key for p in old.progress)!=keys:
            raise ConflictError("review membership changed")
        uncertain = {p.step.key for p in old.resume(tuple(steps),()).progress if p.status=="review"}
        if set(reset)!=uncertain:
            raise ConflictError("reconcile uncertain steps before resume")
    elif reset:
        raise ValueError("unexpected reconciliation")
    start = Start(project,session_id,revision,action,previous.run_id if previous else None,
                  previous.version if action=="resume" else None)
    run = service.start(write(),start,tuple(steps),goal_ref=GOAL)
    try:
        version,state = service.snapshot(read(),run)
        for key in reset:
            version = service.advance(write(),run,version,key,"reset_reviewed")
        version,state = service.snapshot(read(),run)
        if state.ready:
            revisions = {s.key:s.revision for s in steps if s.key in state.ready}
            version = wave(service,run,version,revisions,transport,timeout,cancelled)
        service.finish(write(),run,version,"completed")
        return run
    except BaseException:
        service.recover_orphans(write(),(run,))
        raise

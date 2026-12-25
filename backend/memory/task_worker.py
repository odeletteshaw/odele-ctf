"""Host-authorized, tool-free task batches over a private Worker connection."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
import multiprocessing as mp
from multiprocessing.reduction import recv_handle, send_handle
import socket
from time import perf_counter
from uuid import uuid4

from .billing import charge_id
from .calls import acknowledge
from .client import MemoryClient
from .context import parse_card
from .contracts import ConflictError, Query, Request
from .database import now_ms
from .evaluation import Trace
from .formation import digest


@dataclass(frozen=True)
class Task:
    node: str
    query: Query
    prompt: str
    budget: int

    def __post_init__(self):
        # Host supplies fresh task data. Memory history is reconstructed by Access.history.
        for line in self.prompt.splitlines():
            line = line.strip()
            if "Memory data only" in line or "Memory references (data only)" in line:
                raise ValueError("embedded memory block")
            if line.startswith("{") or line.count("\t")==3:
                try:
                    card = parse_card(line)
                except (ValueError,TypeError):
                    continue
                if "claim" in card and ("revision" in card or "ref" in card):
                    raise ValueError("embedded memory card")


def request():
    return Request(uuid4().hex,now_ms()+5000)


def receive(pipe, timeout=30):
    if not pipe.poll(timeout):
        raise TimeoutError("task channel timed out")
    return pipe.recv()


def worker(pipe, provider):
    """Only a trusted host can pass the connection and tool-free model adapter."""
    with pipe:
        while True:
            batch = receive(pipe,120)
            if batch is None:
                return
            grants,tasks = batch
            if (not 1<=len(tasks)<=8 or tuple(t.node for t in tasks)!=tuple(g.node for g in grants)
                    or len({t.node for t in tasks})!=len(tasks)):
                raise ValueError("invalid node grants")
            with socket.socket(fileno=recv_handle(pipe)) as peer, MemoryClient(peer,grants) as client:
                def prepare(task):
                    node = client.bind(task.node)
                    start = perf_counter()
                    hits = node.recall(request(),task.query)
                    ctx = node.assemble(request(),hits,task.budget)
                    latency = (perf_counter()-start)*1000
                    refs = {c.ref:c.revision_id for c in ctx.citations}
                    cards = [parse_card(line) for line in ctx.rendered.splitlines()[1:]]
                    sent = [refs[c["ref"]] if "ref" in c else c["revision"] for c in cards]
                    if (sent!=list(ctx.revision_ids) or provider.count(ctx.rendered)!=ctx.token_cost
                            or ctx.token_cost>task.budget):
                        raise ValueError("invalid context")
                    text = task.prompt+("\n"+ctx.rendered if ctx.rendered else "")
                    trace = Trace(query=task.node,candidates=[e.revision_id for e in hits.entries],
                                  selected=list(ctx.revision_ids),sent=sent,
                                  memory_tokens=ctx.token_cost,retrieval_ms=latency)
                    return node,ctx,text,trace

                with ThreadPoolExecutor(len(tasks)) as pool:
                    try:
                        prepared = list(pool.map(prepare,tasks))
                    except ConflictError:
                        pipe.send((None,None,None,None))
                        return
                for task,(node,ctx,text,trace) in zip(tasks,prepared,strict=True):
                    nonce = uuid4().hex
                    plan = dict(input_digest=digest(task.prompt),base=provider.count(task.prompt),prompt=provider.count(text),
                                candidates=trace.candidates)
                    pipe.send((nonce,plan["prompt"],digest(text),tuple(trace.sent)))
                    if receive(pipe)!=nonce:
                        raise ValueError("dispatch mismatch")
                    if node.validate_context(Request(nonce,now_ms()+5000),ctx,dispatch=plan)!="send":
                        pipe.send((nonce,None,None,0))
                        return
                    metered = getattr(provider,"send_metered",None)
                    response = (metered(text,charge_id(node.attempt_id+":"+nonce))
                                if metered is not None else provider.send(text))
                    output = provider.count(response["answer"])
                    if node.validate_context(request(),ctx,after=True)!="send":
                        # Retain billing data, never release a tainted answer to the host.
                        receipt = {k:response[k] for k in ("id","usage","model") if k in response}
                        pipe.send((nonce,dict(receipt,answer=""),None,output))
                        return
                    pipe.send((nonce,response,trace,output))
                if any(n.validate_context(request(),c,after=True)!="send" for n,c,_,_ in prepared):
                    pipe.send("invalidated")
                    return
            pipe.send("done")


@contextmanager
def task_worker(provider):
    """Dispatch across the standard worker boundary. Never accept a user-supplied adapter."""
    from backend.worker import worker_main
    ctx = mp.get_context("spawn")
    host,child = ctx.Pipe()
    proc = ctx.Process(target=worker_main,args=({},None,None),
                       kwargs={"tool_free":(child,provider)},daemon=True)
    with host,child:
        proc.start()
        child.close()
        try:
            def submit(peer,grants,tasks,invoke,*,server):
                server.check_tasks(grants,tasks)
                host.send((grants,tasks))
                send_handle(host,peer.fileno(),proc.pid)
                rows = []
                for task,grant in zip(tasks,grants,strict=True):
                    nonce,n,input_hash,selected = receive(host)
                    if nonce is None:
                        raise ConflictError("context unavailable")
                    invalid = False
                    def send(model,max_input,max_output):
                        nonlocal invalid
                        host.send(nonce)
                        key,response,trace,output = receive(host)
                        if key!=nonce:
                            raise ValueError("misrouted response")
                        if response is None:
                            raise ConflictError("dispatch invalidated")
                        acknowledge(server,grant,nonce,response,"discarded" if trace is None else "returned",
                                    output,expected_model=model)
                        if trace is None:
                            invalid = True
                            return response
                        if trace.query!=task.node:
                            raise ValueError("misrouted response")
                        rows.append((response["answer"],trace))
                        return response
                    send.request_id = grant.attempt+":"+nonce
                    send.input_hash = input_hash
                    send.selected = selected
                    invoke(n,256,send)
                    if invalid:
                        raise ConflictError("result invalidated in flight")
                status = receive(host)
                if status=="invalidated":
                    raise ConflictError("batch invalidated")
                if status!="done":
                    raise ValueError("incomplete batch")
                return rows
            yield submit
            host.send(None)
            proc.join(5)
            if proc.exitcode!=0:
                raise RuntimeError("task worker did not exit cleanly")
        finally:
            if proc.is_alive():
                proc.kill()
            proc.join()
            proc.close()

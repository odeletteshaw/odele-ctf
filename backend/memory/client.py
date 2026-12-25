"""Worker side: one dispatcher per channel and one bound view per node."""
from concurrent.futures import Future
from dataclasses import asdict
import json
import threading
from uuid import uuid4

from .contracts import ConflictError, Context, Feedback, Proposal, Query, Recall, Request, Write
from .database import now_ms, remaining
from .wire import BusyError, Channel, ERRORS, Grant, VERSION, context, recall


class MemoryClient:
    def __init__(self, sock, grants: tuple[Grant, ...], *, retries=1, timeout_ms=1500):
        if retries < 0 or timeout_ms <= 0:
            raise ValueError("invalid retry policy")
        self._channel = Channel(sock)
        self.retries, self.timeout_ms = retries, timeout_ms
        self._lock = threading.Lock()
        self._pending = {}
        self._closed = False
        self._nodes = {g.node: NodeClient(self, g) for g in grants}
        self._reader = threading.Thread(target=self._dispatch, daemon=True, name="memory-responses")
        self._reader.start()

    def bind(self, node_id: str):
        return self._nodes[node_id]

    def _dispatch(self):
        try:
            while True:
                msg = self._channel.receive()
                with self._lock:
                    if msg.get("type") == "invalidate":
                        for node in self._nodes.values():
                            if node.attempt_id == msg["attempt"]:
                                node._invalid.set()
                        for (_, attempt, _), f in self._pending.items():
                            if attempt == msg["attempt"] and not f.done():
                                f.set_exception(ConflictError("memory invalidated"))
                        continue
                    key = (msg["request"], msg["attempt"], msg["nonce"])
                    future = self._pending.get(key)
                    if future is None or future.done():
                        continue
                    if "error" in msg:
                        future.set_exception(ERRORS.get(msg["error"], RuntimeError)(msg["error"]))
                    else:
                        future.set_result(msg["result"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        finally:
            self._stop()

    def _stop(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for f in self._pending.values():
                if not f.done():
                    f.set_exception(ConnectionError("memory channel closed"))
            for node in self._nodes.values():
                node._invalid.set()
        self._channel.close()

    def close(self):
        self._stop()
        self._reader.join(timeout=2)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _call(self, node, req, method, args):
        if not isinstance(req.request_id, str) or not 0 < len(req.request_id) <= 128:
            raise ValueError("invalid request id")
        for index in range(self.retries+1):
            deadline = min(req.deadline_ms, now_ms()+self.timeout_ms)
            remaining(deadline)
            rid = uuid4().hex if index else req.request_id
            key = (rid, node.attempt_id, uuid4().hex)
            future = Future()
            with self._lock:
                if self._closed:
                    raise ConnectionError("closed")
                if node._invalid.is_set():
                    raise ConflictError("expired binding")
                self._pending[key] = future
            try:
                msg = dict(v=VERSION, request=rid, nonce=key[2], attempt=node.attempt_id,
                           token=node._grant.token, method=method, args=args, deadline=deadline,
                           operation=req.operation_id if isinstance(req, Write) else None)
                self._channel.send(msg, deadline)
                result = future.result(timeout=remaining(deadline)/1000)
                remaining(deadline)
                if node._invalid.is_set():
                    raise ConflictError("expired binding")
                return result
            except (TimeoutError, BusyError):
                if index == self.retries:
                    raise
            finally:
                with self._lock:
                    self._pending.pop(key, None)


class NodeClient:
    def __init__(self, client: MemoryClient, grant: Grant):
        self._client, self._grant = client, grant
        self._invalid = threading.Event()

    @property
    def attempt_id(self):
        return self._grant.attempt

    def wait_invalidated(self, timeout: float) -> bool:
        return self._invalid.wait(timeout)

    def recall(self, req: Request, query: Query) -> Recall:
        return recall(self._client._call(self, req, "recall", asdict(query)))

    def assemble(self, req: Request, recalled: Recall, available_tokens: int) -> Context:
        args = dict(recall=asdict(recalled), available=available_tokens)
        return context(self._client._call(self, req, "assemble", args))

    def validate_context(self, req: Request, value: Context, *, after=False, dispatch=None) -> str:
        try:
            args = asdict(value)
            if dispatch is not None and not after:
                args["dispatch"] = dict(dispatch,nonce=req.request_id)
            return self._client._call(self, req, "revalidate" if after else "validate", args)
        except ConflictError:
            return "rebuild"
        except (OSError, RuntimeError, ValueError):
            return "pause"

    def observe(self, req: Write, kind: str, sanitized_json: str, sources: tuple[str, ...]) -> str:
        return self._client._call(self, req, "observe",
                                  dict(kind=kind, data=json.loads(sanitized_json), sources=sources))

    def propose(self, req: Write, proposal: Proposal) -> str:
        return self._client._call(self, req, "propose", asdict(proposal))

    def feedback(self, req: Write, signal: Feedback) -> str:
        return self._client._call(self, req, "feedback", asdict(signal))

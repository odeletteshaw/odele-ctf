"""Private local JSON transport. Only socket handles cross the spawn boundary."""
from dataclasses import dataclass
import json
import select
import socket
import struct
import threading

from .contracts import Citation, ConflictError, Context, Entry, Recall, Snapshot
from .database import remaining

MAX_FRAME = 512 * 1024
VERSION = 1


class BusyError(RuntimeError):
    pass


ERRORS = {t.__name__: t for t in (
    BusyError, ConflictError, TimeoutError, ValueError, PermissionError, ConnectionError, RuntimeError
)}


@dataclass(frozen=True, slots=True)
class Grant:
    node: str
    attempt: str
    token: str
    snapshot: Snapshot


def context(data):
    return Context(data["attempt_id"], Snapshot(**data["snapshot"]), tuple(data["revision_ids"]),
                   tuple(data["dependency_ids"]), data["rendered"], data["token_cost"],
                   tuple(data["missing_required"]), data["binding_id"], data["available_tokens"],
                   tuple(Citation(c["ref"], c["revision_id"], tuple(c["source_refs"]), c["groups"])
                         for c in data.get("citations", ())),
                   tuple(data.get("keywords", ())))


def recall(data):
    entries = tuple(Entry(**{**e, "source_refs": tuple(e["source_refs"])}) for e in data["entries"])
    return Recall(data["attempt_id"], Snapshot(**data["snapshot"]), data["status"], entries,
                  data["binding_id"], tuple(data.get("keywords", ())))


class Channel:
    """One reader, serialized deadline-bounded sends. Close on incomplete frames."""
    def __init__(self, sock: socket.socket):
        self.sock = sock
        sock.setblocking(False)
        self.lock = threading.Lock()

    def close(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()

    def send(self, data: dict, deadline: int):
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        if len(raw) > MAX_FRAME:
            raise ValueError("frame too large")
        frame = memoryview(struct.pack("!I", len(raw)) + raw)
        if not self.lock.acquire(timeout=remaining(deadline)/1000):
            raise TimeoutError("send queue busy")
        try:
            while frame:
                if not select.select([], [self.sock], [], remaining(deadline)/1000)[1]:
                    raise TimeoutError("send timed out")
                try:
                    size = self.sock.send(frame)
                except BlockingIOError:
                    continue
                if not size:
                    raise ConnectionError("closed")
                frame = frame[size:]
        except BaseException:
            if len(frame) < len(raw)+4:
                self.close()
            raise
        finally:
            self.lock.release()

    def receive(self):
        def read(size):
            data = bytearray()
            while len(data) < size:
                if not select.select([self.sock], [], [], 0.2)[0]:
                    continue
                try:
                    chunk = self.sock.recv(size-len(data))
                except BlockingIOError:
                    continue
                if not chunk:
                    raise ConnectionError("peer closed")
                data.extend(chunk)
            return data
        size, = struct.unpack("!I", read(4))
        if not 0 < size <= MAX_FRAME:
            raise ValueError("bad frame length")
        msg = json.loads(read(size))
        if not isinstance(msg, dict) or msg.get("v") != VERSION:
            raise ValueError("unknown protocol")
        return msg

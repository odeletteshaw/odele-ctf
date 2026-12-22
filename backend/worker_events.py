"""Session-local queue adapter. Only observed events enter the report history."""

import time
from copy import deepcopy
from threading import Lock
from typing import Any, Protocol


class EventSink(Protocol):
    def put(self, event: dict[str, Any]) -> None: ...


class WorkerChannel:
    def __init__(self, events: EventSink, guidance, approvals=None, replies=None):
        self._events = events
        self._guidance = guidance
        self.approvals = approvals
        self.replies = replies
        self.history: list[dict[str, Any]] = []
        self._target_gone = False
        self._lock = Lock()
        self._finished = False

    def put(self, event: dict[str, Any]) -> None:
        with self._lock:
            if not self._finished:
                self._events.put(deepcopy(event))

    def finish(self) -> None:
        with self._lock:
            if not self._finished:
                self._finished = True
                self._events.put({"type": "__done__"})

    def observe(self, event: dict[str, Any]) -> None:
        with self._lock:
            if self._finished:
                return
            event = deepcopy(event)
            self.history.append(deepcopy(event))
            # 实例失效：工具响应里出现 "target not found" 时，发一个错误状态让 controller
            # 重新启动环境（而不是让 agent 在死实例上空耗到回合耗尽）。
            if (not self._target_gone
                    and event.get("type") == "tool_result"
                    and event.get("trusted", True) is not False
                    and "target not found" in str(event.get("output", "")).lower()):
                self._target_gone = True
                self._events.put({"type": "status", "status": "error", "error": "TARGET_NOT_FOUND"})
            self._events.put(event)

    def guidance(self) -> str | None:
        try:
            return self._guidance.get_nowait()
        except Exception:
            return None

    def ask_user(self, request: dict[str, Any]) -> str:
        """Emit an @mention and return at once — never block waiting for the user.
        The run ends as needs_human (see the status decision below) and the
        autosolve loop moves on to the next challenge."""
        if self.replies is None:
            return "No user is attached to this run; proceed with best effort."
        self.put({"type": "mention", "status": "pending", **request})
        self.put({"type": "mention", "status": "timeout", **request})
        return ("No reply from the user (marked needs_human); "
                "stop here and let the human take over this challenge.")

    def approve(self, request: dict[str, Any]) -> bool:
        """Block until the user approves/rejects this DAG node (or time out)."""
        if self.approvals is None:
            return True
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            try:
                node, approved = self.approvals.get(timeout=1)
            except Exception:
                continue
            if str(node) in (str(request.get("node")), "*"):
                return bool(approved)
        self.put({"type": "approval", "status": "timeout", **request})
        return False

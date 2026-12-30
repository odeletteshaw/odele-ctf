"""Parent-side session management. Each Session is a challenge solve running in its own
subprocess; the manager spawns them, drains their event queues, and aggregates state so
the view can render a conversation and a rich status panel per session.

Sessions are persisted to SQLite (~/.odele-ctf/sessions.db). Only session metadata is
loaded at startup; transcripts are loaded lazily on selection and saved incrementally,
so a long history no longer forces an 8 MB JSON file to be read and rewritten on every
change."""

from copy import copy, deepcopy
import itertools
from contextlib import ExitStack
from backend.memory.host import exclusive
import json
import multiprocessing as mp
import queue
import sqlite3
import threading
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.memory.contracts import ConflictError
from backend.memory import lifecycle
from backend.memory.runtime import RunService
from backend.memory.transaction import Store
from backend.memory.session_cleanup import closed_runs, erase
from backend.memory.switch import active_count, mode, project_id
from backend import db  # noqa: E402
from backend.session_tokens import TokenPool
from backend.worker import worker_main  # noqa: E402

# spawn is the safe start method on macOS (fork + threads is unsafe there).
_CTX = mp.get_context("spawn")


def fresh_state() -> dict[str, Any]:
    """Default per-session state: the status panel values the UI renders."""
    return {
        "status": "idle",
        "replies": 0,
        "tool_calls": 0,
        "thinking": "",
        "flag": None,
        "flag_candidates": [],
        "paths": [],
        "tools_used": {},
        "writeup": "",
        "roles": [],
        "approvals": [],
        "messages": [],
        "mentions": [],
        "error": None,
        "done": False,
    }


class Session:
    _ids = itertools.count(1)

    def __init__(self, spec: dict[str, Any], title: str, category: str,
                 folder: str | None = None, inherit: "Session | None" = None) -> None:
        self.id = next(Session._ids)
        self.spec = db.session_spec(spec)
        self.category = category
        self.title = title
        self.folder = folder
        self._init_channels()
        self._proc: Any = None  # created in start()
        self._solve_wave = None  # (store, project) for a single-agent solve, else None
        self._team_wave = None  # (store, project, team, category) for a team solve
        self._memory_server = None  # P1 solve wave, sealed once the worker finishes
        self._memory_grants = None
        self._memory_version = None  # last checkpoint version advanced by the host
        self.started_at: float | None = None
        self.created_at: float | None = time.time()
        self.updated_at: float | None = self.created_at
        self.transcript: list[dict[str, Any]] = []
        self._saved_metadata = None
        self._saved_events = -1
        self._loaded = True  # transcript is fully in memory (False for restored sessions)
        self._stale_env = False  # set when restored mid-run: may hold an un-cleaned container
        self.task_answers: dict[str,str] = {}  # delivery only, never restored or used as history
        self.state: dict[str, Any] = fresh_state()
        if inherit is not None:
            # A continued session carries the previous attempt's findings forward so the
            # Findings panel isn't blank and the model builds on them instead of redoing them.
            self.state["paths"] = list(inherit.state.get("paths") or [])
            self.state["tools_used"] = dict(inherit.state.get("tools_used") or {})
            note = f"↳ continued from “{inherit.title}” — findings carried over"
            paths = self.state["paths"]
            if paths:
                preview = ", ".join(str(p) for p in paths[:6])
                note += f": {preview}{' …' if len(paths) > 6 else ''}"
            self.transcript.append({"type": "note", "text": note})

    def _init_channels(self):
        self.target_gone = False
        # The memory task Worker uses its own pipe. These queues stay in the host.
        channel = queue.SimpleQueue if self.spec.get("kind")=="memory-task" else _CTX.Queue
        self.events = channel()
        self._guidance = channel()
        self._approvals = channel()
        self._replies = channel()

    @staticmethod
    def platform_credentials(spec: dict) -> dict:
        if "ctf2_token_ref" not in spec and "token_refs" not in spec:
            return {}
        from backend.settings import settings

        return TokenPool(settings.tokens()).for_worker(spec)

    def worker_alive(self) -> bool:
        return self._proc is not None and self._proc.is_alive() is True

    def require_restartable(self) -> None:
        if self.worker_alive() or not self.state["done"]:
            raise ConflictError("previous attempt still active")

    def start(self, *, credentials: dict | None = None) -> None:
        if self.category=="preference-review" or self.spec.get("kind")=="memory-task":
            raise ConflictError("use the trusted host entry")
        worker_spec = db.session_spec(self.spec)
        if credentials is None:
            credentials = self.platform_credentials(worker_spec)
        worker_spec.pop("ctf2_token_ref", None)
        worker_spec.pop("token_refs", None)
        worker_spec.update(credentials)
        if "token_index" in credentials:
            self.spec["token_index"] = credentials["token_index"]
        if worker_spec.pop("use_direction_key", False):
            from backend.settings import settings

            direction = worker_spec.get("category") or self.category
            worker_spec["llm_api_key"] = settings.llm_key_for_direction(direction)
        # Open the P1 memory wave only for a real solve (the manager marks it via
        # _solve_wave/_team_wave). Test/lifecycle paths mock start(), so they never
        # reach here.
        solve_memory = None
        worker_peer = None
        if self.state.get("session_run"):
            if self._solve_wave is not None:
                from backend.memory.solve import open_solve_wave, SOLVE_FIELDS, derive_keywords
                store, project = self._solve_wave
                # Bind one fixed keyword set for the whole run from the task text, so the
                # single-agent recall actually surfaces relevant lessons (per-turn query
                # derivation is a later increment). The worker reconstructs the same query.
                memory_keywords = derive_keywords(
                    self.spec.get("name"), self.spec.get("description"), self.title)
                worker_spec["memory_keywords"] = memory_keywords
                server, peer, grants = open_solve_wave(
                    store, project, self.state["session_run"], propose=True, fields=SOLVE_FIELDS,
                    keywords=memory_keywords)
            elif self._team_wave is not None:
                from backend.memory.solve import SOLVE_FIELDS
                from backend.memory.team_wave import open_team_wave
                store, project, team, category = self._team_wave
                server, peer, grants = open_team_wave(
                    store, project, self.state["session_run"], team, category,
                    propose=True, fields=SOLVE_FIELDS)
            else:
                server = peer = grants = None
            if server is not None:
                self._memory_server = server
                self._memory_grants = grants
                worker_peer = peer
                solve_memory = (peer, grants)
        self._proc = _CTX.Process(
            target=worker_main,
            args=(worker_spec, self.events, self._guidance, self._approvals, self._replies,
                  solve_memory),
            daemon=True,
        )
        self.started_at = time.time()
        self.state["status"] = "running"
        try:
            self._proc.start()
        except BaseException:
            if self._proc.pid is None:
                self._proc = None
                self.state.update(status="error", done=True, error="Worker 启动失败")
            if self._memory_server is not None:
                self._memory_server.close()
                self._memory_server = self._memory_grants = None
            raise
        if worker_peer is not None:
            # The child owns a duplicated fd now; drop the parent's copy.
            worker_peer.close()

    def stop(self) -> None:
        """Interrupt the running solve by terminating its subprocess."""
        if getattr(self,"_host_stop",None) is not None:
            self._host_stop.set()
            return
        if self._proc and self._proc.is_alive():
            self._proc.terminate()
            self._proc.join(timeout=3)
            if self._proc.is_alive():
                self._proc.kill()
                self._proc.join(timeout=3)
                if self.worker_alive():
                    raise ConflictError("worker did not stop")
        self.target_gone = False
        if self.state.get("error") == "TARGET_NOT_FOUND":
            self.state["error"] = None
        self.state["status"] = "cancelled"
        self.state["done"] = True

    def seal_memory(self, store, project) -> None:
        """Seal the P1 memory wave once the worker finished (idempotent)."""
        if self._memory_server is None:
            return
        server, grants = self._memory_server, self._memory_grants
        self._memory_server = self._memory_grants = None
        run_id = self.state.get("session_run")
        if not run_id:
            server.close()
            return
        try:
            if len(grants) > 1:
                # Multi-node team wave: publish staged proposals and mark attempts
                # completed, then close the server (no metering -> no commit_wave/
                # publish_results). Proposals become candidates via consolidate_proposals
                # at lifecycle close.
                from backend.memory.team_wave import seal_team_wave
                seal_team_wave(store, project, run_id, server)
                return
            from backend.memory.solve import seal_solve_wave
            seal_solve_wave(store, project, run_id, server, grants,
                            solved=self.state.get("status") == "solved")
        except Exception as error:  # seal_solve_wave already closed the server
            print(f"[memory] seal failed: {error}", flush=True)

    def record_input(self, text: str) -> None:
        """Keep original user entries independently of the rolling chat window."""
        self.state.setdefault("review_inputs", []).append(text)

    def reset(self, spec: dict[str, Any]) -> None:
        """Reuse this session (keeping its id) for a fresh attempt with a new spec."""
        # Display-only history stays in session state, outside the worker spec.
        history = list(self.state.get("reviews", []))
        history.append({
            "status": self.state["status"],
            "error": self.state.get("error"),
            "inputs": self.state.get("review_inputs", []),
            "writeup": self.state.get("writeup", ""),
            "summaries": self.state.get("review_summaries", []),
        })
        self.spec = db.session_spec(spec)
        self._init_channels()
        self._proc = None
        self._solve_wave = None
        self._team_wave = None
        self._memory_server = None
        self._memory_grants = None
        self._memory_version = None
        self.started_at = None
        self.transcript = []
        self._saved_events = -1
        self._loaded = True
        self.task_answers = {}
        self.state = fresh_state()
        self.state["reviews"] = history

    def send_guidance(self, text: str) -> None:
        text = text.strip()
        if text:
            self._guidance.put(text)

    def reply(self, text: str) -> None:
        """Answer a role's @mention (the ask_user tool blocks until this arrives)."""
        text = text.strip()
        if text and self._replies is not None:
            self._replies.put(text)

    def approve(self, node_id: str, approved: bool) -> None:
        """Resolve a pending DAG-node approval for the worker process."""
        if self._approvals is not None:
            self._approvals.put((str(node_id), bool(approved)))

    def is_running(self) -> bool:
        return not self.state["done"] and (
            self.state["status"] == "running" or self.worker_alive()
        )

    def drain(self) -> list[dict[str, Any]]:
        """Pull all pending events from the subprocess; update state and transcript."""
        # A forcibly stopped producer can leave a partially written queue.
        # A new attempt owns new queues, so never consume the old one again.
        if self.state["done"] or self.events is None:
            return []
        new: list[dict[str, Any]] = []
        while True:
            try:
                event = self.events.get_nowait()
            except Exception:
                break
            if not isinstance(event, dict):
                continue
            if event.get("type") == "__done__":
                self.state["done"] = True
                if self.state["status"] == "running":
                    self.state.update(status="error", error="进程结束但未报告最终状态")
                break
            try:
                self._apply(event)
            except Exception:
                pass  # a malformed event must never stop this session's drain
            self.transcript.append(event)
            new.append(event)
        # reap the subprocess once it has finished, so it doesn't linger as a zombie
        if self.state["done"] and self._proc:
            self._proc.join(timeout=0)
        return new

    def _apply(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "title":
            # ctf2 拿题后回报真实题目名（打题会话一开始只写「方向 打题」）。
            self.title = event.get("title") or self.title
        elif kind == "agent":
            self.state["thinking"] = event["text"]
            self.state["replies"] += 1
        elif kind == "tool_call":
            self.state["tool_calls"] += 1
            name = event.get("name", "?")
            self.state["tools_used"][name] = self.state["tools_used"].get(name, 0) + 1
            args = event.get("args")
            path = args.get("path") if isinstance(args, dict) else None
            if path and path not in self.state["paths"]:
                self.state["paths"].append(str(path))
        elif kind == "status":
            if event.get("error") == "TARGET_NOT_FOUND":
                # A later failure message may replace the display text.
                self.target_gone = True
            self.state["status"] = event.get("status", self.state["status"])
            if event.get("verification"):
                self.state["verification"] = event["verification"]
                self.state["verification_summary"] = event.get("verification_summary", "")
                self.state["flag"] = None
                self.state["flag_candidates"] = []
            if event.get("flag"):
                self.state["flag"] = event["flag"]
            if event.get("flags"):
                self.state["flag_candidates"] = list(event["flags"])
            # 打题模式：ctf2 拿到的题目 id 存下来，重试时用来重试同一道题。
            if event.get("challenge_id"):
                self.state["challenge_id"] = event["challenge_id"]
                owner = event.get("environment_token_ref")
                if owner and owner in self.spec.get("token_refs", []):
                    self.state["environment_token_ref"] = owner
            if event.get("ground_id"):
                self.state["ground_id"] = event["ground_id"]
            # 提交闸门：审核通过 + 对外提交目标 → 候选与审核结论存 state 等真人采用/驳回。
            if event.get("pending_adoption"):
                self.state["pending_adoption"] = dict(event["pending_adoption"])
            # The worker's "why" (crash traceback, or "no verifiable flag") is the
            # failure reason shown in the detail panel; keep it even though status
            # changes (e.g. done → failed) are overwritten later by the controller.
            if event.get("error"):
                self.state["error"] = event["error"]
        elif kind == "writeup":
            self.state["writeup"] = event.get("text", "")
        elif kind == "step":
            # Fine-grained solve progress: the manager advances the matching P1 step.
            self.state.setdefault("pending_steps", []).append(
                (event.get("key"), event.get("artifact") or ""))
        elif kind == "role":
            roles = self.state.setdefault("roles", [])
            roles.append({
                "role": event.get("role"),
                "name": event.get("name"),
                "node": event.get("node"),
                "status": event.get("status"),
                "summary": event.get("summary", ""),
            })
            if event.get("summary"):
                self.state.setdefault("review_summaries", []).append(roles[-1])
            del roles[:-60]  # keep the timeline bounded
        elif kind == "message":
            messages = self.state.setdefault("messages", [])
            messages.append({
                "from": event.get("from"),
                "to": event.get("to"),
                "text": event.get("text", ""),
                "node": event.get("node"),
                "kind": event.get("kind"),
                "ts": event.get("ts"),
            })
            del messages[:-200]
        elif kind == "review":
            # A14 独立审核结论（通过/退回/待确认 + 逐项原因），供单题工作台渲染。
            self.state["review"] = {
                "verdict": event.get("verdict"),
                "reasons": list(event.get("reasons") or []),
                "needs": event.get("needs") or "",
                "flags": list(event.get("flags") or []),
            }
        elif kind == "mention":
            mentions = self.state.setdefault("mentions", [])
            node = event.get("node")
            if event.get("status") == "pending":
                mentions.append({"node": node, "from": event.get("from"),
                                 "text": event.get("text", ""), "status": "pending"})
            else:
                for item in reversed(mentions):
                    if item.get("node") == node and item.get("status") == "pending":
                        item["status"] = event.get("status")
                        item["reply"] = event.get("reply", "")
                        break
            del mentions[:-40]
        elif kind == "approval":
            approvals = self.state.setdefault("approvals", [])
            node = event.get("node")
            if event.get("status") == "pending":
                approvals.append({"node": node, "role": event.get("role"),
                                  "task": event.get("task"), "status": "pending"})
            else:
                for item in reversed(approvals):
                    if item.get("node") == node and item.get("status") == "pending":
                        item["status"] = event.get("status")
                        break
            del approvals[:-40]

    def persistence_metadata(self):
        return self.category, self.title, self.folder, db.session_spec(self.spec), self.state

    @classmethod
    def from_row(cls, row: tuple) -> "Session":
        """Rebuild a session from a metadata row (no transcript)."""
        s = cls.__new__(cls)
        s.id, s.category, s.title, s.folder, _status, _flag, spec, state, created_at, updated_at = row
        s.spec = db.session_spec(json.loads(spec)) if spec else {}
        s.title = s.title or "session"
        s.target_gone = False
        s.events = None
        s._guidance = None
        s._approvals = None
        s._replies = None
        s._proc = None
        s._solve_wave = None
        s._team_wave = None
        s._memory_server = None
        s._memory_grants = None
        s._memory_version = None
        s.started_at = None
        s.created_at = created_at
        s.updated_at = updated_at if updated_at is not None else created_at
        s.transcript = []
        s.task_answers = {}
        s._loaded = False  # transcript loads lazily on selection
        s._stale_env = False
        # Restored sessions are never running; merge the stored state over the defaults
        # so rows persisted before a state key existed still render. A status saved
        # mid-run (running/preparing) has no subprocess behind it after a restart.
        restored = json.loads(state) if state else {}
        s.state = {**fresh_state(), "done": True, **restored}
        if "reviews" not in restored and "review_inputs" not in restored:
            # Older sessions only have the context and the remaining chat window.
            entries = str(s.spec.get("context") or "").split("[用户补充] ")[1:]
            notes = [item.strip() for item in entries if item.strip()]
            for msg in s.state["messages"] or []:
                if msg.get("from") == "你" and msg.get("text") and msg["text"] not in notes:
                    notes.append(msg["text"])
            s.state["review_inputs"] = notes
        s.state.setdefault("review_summaries", [r for r in (s.state["roles"] or []) if r.get("summary")])
        if (s.state.get("status") in ("running", "preparing")
                or (s.state.get("session_run") and not s.state.get("done"))):
            s.state["status"] = "cancelled"
            s.state["done"] = True
            s._stale_env = True  # 上次运行遗留：可能有未清理的容器环境
        s._saved_events = 0
        s._saved_metadata = None if s._stale_env else deepcopy(s.persistence_metadata())
        return s


class Manager:
    """Holds the open sessions, their folders, and which session is active."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else db.DEFAULT_PATH
        self._persistence = threading.RLock()
        self._resources = ExitStack()
        try:
            self._resources.enter_context(exclusive(self.path))
            self._db = db.connect(self.path)
            self._resources.callback(self._db.close)
            self.memory_mode = mode(self._db)
            self.memory_project = project_id()
            if self.memory_mode=="p1":
                from backend.memory.disputes import reconcile_existing
                reconcile_existing(Store(self.path),self.memory_project)
            self.sessions: list[Session] = []
            self.folders: list[str] = []
            self.active: Session | None = None
            self._last_save = 0.0  # throttle live transcript persistence
            self._load()
        except BaseException:
            self._resources.close()
            raise

    def close(self) -> None:
        with self._persistence:
            if any(getattr(s,"_host_stop",None) is not None for s in self.sessions):
                raise ConflictError("cannot release host during dispatch")
            for session in self.sessions:
                if session._proc is not None and session.is_running() and session._proc.is_alive() is True:
                    session.stop()
            self._resources.close()

    def require_tasks(self):
        with self._persistence:
            if self.memory_mode not in ("legacy","p1") or mode(self._db)!=self.memory_mode:
                raise ConflictError("task dispatch suspended")

    def enforce_stop(self):
        try:
            self.require_tasks()
            return False
        except ConflictError:
            with self._persistence:
                changed = False
                for session in self.sessions:
                    if session.is_running():
                        session.stop()
                        changed |= session.state["done"]
                if changed:
                    self.save()
            return True

    def _load(self) -> None:
        self.folders = [r[0] for r in self._db.execute("SELECT name FROM folders")]
        self._saved_folders = set(self.folders)
        rows = self._db.execute(
            "SELECT id, category, title, folder, status, flag, spec, state, created_at, updated_at "
            "FROM sessions ORDER BY id"
        ).fetchall()
        repaired = False
        for row in rows:
            try:
                session = Session.from_row(row)
            except Exception:
                continue
            rid = session.state.get("session_run")
            if rid and (self.memory_mode=="recovery" or
                        (session.spec.get("kind")=="memory-task" and self.memory_mode=="p1")):
                # This single-host Manager owns recovery after the prior host has exited.
                status = self._task_status(session,rid)
                if status=="running":
                    RunService(Store(self.path),self.memory_project).recover_orphans(lifecycle.write(),(rid,))
                    status = self._task_status(session,rid)
                if row[4]!=status or session.state["status"]!=status or not session.state["done"]:
                    session.state.update(status=status,done=True)
                    # The indexed status alone may be stale even if JSON matches.
                    session._saved_metadata = None
                    repaired = True
            self.sessions.append(session)
        if self.sessions:
            Session._ids = itertools.count(max(s.id for s in self.sessions) + 1)
        # 恢复自 running 的 session 状态已改为 cancelled，立即持久化，避免重启后数据库仍显示 running
        if repaired or any(getattr(s, "_stale_env", False) for s in self.sessions):
            self.save()

    def _task_status(self,session,rid):
        row = self._db.execute("""SELECT status FROM runs WHERE session_id=? AND project_id=?
            AND run_id=?""",(session.id,self.memory_project,rid)).fetchone()
        if not row:
            raise ConflictError("missing or foreign task run")
        return row[0]

    def load_transcript(self, session: Session) -> list[dict[str, Any]]:
        """Load a restored session's transcript from the DB on first selection."""
        with self._persistence:
            if session._loaded:
                return session.transcript
            row = self._db.execute(
                "SELECT transcript FROM sessions WHERE id=?", (session.id,)
            ).fetchone()
            if row and row[0]:
                session.transcript = json.loads(row[0])
            session._saved_events = len(session.transcript)
            session._loaded = True
            return session.transcript

    def save(self) -> None:
        with self._persistence:
            folders = set(self.folders)
            with self._db:
                changes = self._save()
                for name in folders - self._saved_folders:
                    self._db.execute("INSERT OR IGNORE INTO folders(name) VALUES (?)", (name,))
                for name in self._saved_folders - folders:
                    self._db.execute("DELETE FROM folders WHERE name=?", (name,))
            # Publish snapshots only after COMMIT. Failed writes remain retryable.
            self._saved_folders = folders
            for session, metadata, count, stamp in changes:
                session._saved_metadata = metadata
                session._saved_events = count
                session.updated_at = stamp

    def _save(self):
        changes = []
        for s in self.sessions:
            metadata = s.persistence_metadata()
            # Within an attempt the event log is append-only. reset() invalidates
            # the cursor even if the next attempt has exactly as many events.
            count = len(s.transcript)
            history_changed = s._loaded and count != s._saved_events
            if not history_changed and metadata == s._saved_metadata:
                continue
            run_id = s.state.get("session_run")
            if (run_id and self.memory_mode=="p1" and s.state.get("done")
                    and self._db.execute("SELECT 1 FROM runs WHERE run_id=? AND status='running'",
                                         (run_id,)).fetchone()):
                prev = self._db.row_factory
                self._db.row_factory = sqlite3.Row
                try:
                    lifecycle.close(self._db,self.memory_project,s.id,run_id,s.state)
                finally:
                    self._db.row_factory = prev
            snapshot = deepcopy(metadata)
            category, title, folder, spec, state = snapshot
            stamp = time.time() if s._saved_metadata is not None or s._loaded else s.updated_at
            values = (category, title, folder, state.get("status"), state.get("flag"),
                      json.dumps(spec, ensure_ascii=False), json.dumps(state, ensure_ascii=False))
            if history_changed:
                self._db.execute(
                    "INSERT INTO sessions "
                    "(id,category,title,folder,status,flag,spec,state,transcript,created_at,updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                    "category=excluded.category,title=excluded.title,folder=excluded.folder,"
                    "status=excluded.status,flag=excluded.flag,spec=excluded.spec,state=excluded.state,"
                    "transcript=excluded.transcript,updated_at=excluded.updated_at",
                    (s.id, *values, json.dumps(s.transcript, ensure_ascii=False), s.created_at, stamp),
                )
            else:
                self._db.execute(
                    "UPDATE sessions SET category=?,title=?,folder=?,status=?,flag=?,"
                    "spec=?,state=?,updated_at=? WHERE id=?",
                    (*values, stamp, s.id),
                )
            changes.append((s, snapshot, count, stamp))
        return changes

    def new_folder(self, name: str) -> bool:
        name = name.strip()
        if name and name not in self.folders:
            self.folders.append(name)
            self.save()
            return True
        return False

    def delete_folder(self, name: str) -> None:
        """Delete a folder and all its sessions."""
        if name not in self.folders:
            return
        doomed = [s for s in self.sessions if s.folder == name]
        self.delete_many(doomed, folder=name)

    def new_preference_review(self, title, folder=None):
        if mode(self._db)!="p1":
            raise ConflictError("memory unavailable")
        session = Session({},title,"preference-review",folder=folder)
        self.sessions.append(session)
        self.active = session
        self.save()
        return session

    def review_preferences(self, session, keys, transport, **options):
        """Trusted, synchronous review entry. No arbitrary session spec enters this worker."""
        self.require_tasks()
        from backend.memory.review_worker import run_review
        with self._persistence:
            if (session not in self.sessions or session.category!="preference-review" or session.is_running()
                    or getattr(session,"_host_stop",None) is not None or mode(self._db)!="p1"):
                raise ConflictError("review session unavailable")
            session._host_stop = _CTX.Event()
            session.state.update(status="running",done=False)
        try:
            self.save()
            run = run_review(self.path,self.memory_project,session.id,keys,transport,
                             cancelled=session._host_stop,**options)
        except BaseException:
            session.state.update(status="cancelled",done=True)
            raise
        else:
            session.state.update(status="completed",done=True)
            return run
        finally:
            session._host_stop = None
            self.save()

    def new_session(self, spec: dict[str, Any], title: str, category: str,
                    folder: str | None = None, inherit: Session | None = None, *, plan=None, request_id=None) -> Session:
        self.require_tasks()
        if plan is not None:
            from backend.memory.session_tasks import SPEC
            if (spec!=SPEC or inherit is not None or category=="preference-review"
                    or self.memory_mode!="p1" or mode(self._db)!="p1"):
                raise ConflictError("expected a tool-free session")
            session = Session(spec,title,category,folder=folder)
            session.state["status"] = "preparing"
            run = self.start_attempt(session,spec,"new",plan=plan,request_id=request_id,_create=True)
            with self._persistence:
                for current in self.sessions:
                    if current.state.get("session_run")==run:
                        return current
                raise ConflictError("task superseded or removed")
        if request_id is not None or spec.get("kind")=="memory-task":
            raise ConflictError("missing host plan")
        session = Session(spec, title, category, folder=folder, inherit=inherit)
        if self.memory_mode=="p1":
            with self._persistence:
                self.sessions.append(session)
                self.active = session
                session.state["status"] = "preparing"
                self.save()
                self.start_attempt(session,spec,"new")
            return session
        session.start()
        self.sessions.append(session)
        self.active = session
        self.save()
        return session

    def new_pending_session(self, spec: dict[str, Any], title: str, category: str,
                            folder: str | None = None) -> Session:
        """Create a placeholder session that is visible but not yet solving; its spec can be
        filled in and started later with start_solve()."""
        self.require_tasks()
        session = Session(spec, title, category, folder=folder)
        session.state["status"] = "preparing"
        self.sessions.append(session)
        self.active = session
        self.save()
        return session

    def start_pending_session(self, session: Session, spec: dict[str, Any], *, plan=None, request_id=None) -> None:
        self.require_tasks()
        if plan is not None or request_id is not None:
            self.start_attempt(session,spec,"new",plan=plan,request_id=request_id)
            return
        """Give a placeholder session its real spec and start solving it."""
        clean = db.session_spec(spec)
        credentials = session.platform_credentials(clean)
        if self.memory_mode=="p1":
            self.start_attempt(session,clean,"new",credentials=credentials)
            return
        session.spec = clean
        session.start(credentials=credentials)
        self.save()

    def task_output(self, session, key):
        """Return an attributed fragment from a completed task, never from display history."""
        from backend.memory.inputs import _confirmed
        with self._persistence:
            rid = session.state.get("session_run")
            result = getattr(session,"_delivered",None)
            if (session not in self.sessions or mode(self._db)!="p1" or not result
                    or result[0]!=rid or key not in result[1] or self._task_status(session,rid)!="completed"):
                raise ConflictError("original response unavailable")
            service = RunService(Store(self.path),self.memory_project)
            ref = service.history_ref(lifecycle.write(),rid,key)
            return _confirmed(self.memory_project,result[1][key],ref)

    def session_progress(self, session, *, history=False):
        with self._persistence:
            rid = session.state.get("session_run")
            if not rid or session not in self.sessions or self.memory_mode not in ("p1","recovery"):
                return None
            return lifecycle.progress(self.path,self.memory_project,session.id,rid,history)

    def checkpoint_step(self, session, run_id, version, key, action, artifact_ref=None, *, product=None):
        """Only the trusted host may confirm a verified step or reconcile uncertain work."""
        with self._persistence:
            if (self.memory_mode!="p1" or session not in self.sessions
                    or session.spec.get("kind")=="memory-task"
                    or not run_id or session.state.get("session_run")!=run_id
                    or not session.is_running()):
                raise ConflictError("inactive session attempt")
            service = RunService(Store(self.path),self.memory_project)
            return service.advance(lifecycle.write(),run_id,version,key,action,artifact_ref,product=product)

    def _confirm_steps(self, session) -> None:
        """Advance the P1 steps the worker just reported (begin then confirm each)."""
        pending = session.state.pop("pending_steps", [])
        rid = session.state.get("session_run")
        if not pending or not rid or self.memory_mode != "p1":
            return
        service = RunService(Store(self.path), self.memory_project)
        version = session._memory_version
        if version is None:
            version, _ = service.snapshot(lifecycle.write(), rid)
        for key, artifact in pending:
            try:
                version = service.advance(lifecycle.write(), rid, version, key, "begin")
                version = service.advance(lifecycle.write(), rid, version, key,
                                          "confirm", artifact or key)
            except Exception as error:
                print(f"[memory] step advance failed ({key}): {error}", flush=True)
                return
        session._memory_version = version

    def _attest_proposals(self, session) -> None:
        """Attest the harvest's published proposals into pending candidates.

        A node ``propose`` event is an unverified model claim (per the P1 invariant
        ``test_published_proposal_requires_host_product``), so it never auto-converts to a
        candidate. The host attests it here — declaring its source/group — to make it a
        reviewable candidate, the solve path's analogue of the tool-free host product.
        """
        rid = session.state.get("session_run")
        # The harvest runs for a solved run, a user-hinted run (needs_human) and a hard
        # failure ("死路" lessons) alike; only a killed/crashed worker has no proposals.
        if (self.memory_mode != "p1" or not rid
                or session.state.get("status") not in ("solved", "failed", "needs_human")):
            return
        from backend.memory.contracts import Proposal
        from backend.memory.longterm import LongTerm
        store = Store(self.path)
        with store.read(self.memory_project, lifecycle.write()) as r:
            rows = [row[0] for row in r.runs.db.execute(
                "SELECT sanitized_json FROM memory_events WHERE run_id=? AND kind='propose' "
                "AND publish_seq IS NOT NULL", (rid,)).fetchall()]
        if not rows:
            return
        longterm = LongTerm(store, self.memory_project)
        for raw in rows:
            proposal = Proposal(**json.loads(raw))
            bound = Proposal(proposal.kind, proposal.logical_key, proposal.claim,
                             proposal.conditions_json, ())
            try:
                longterm.propose_verified(lifecycle.write(), bound,
                                          group=f"run:{rid}", source=f"harvest:{session.id}")
            except Exception as error:
                print(f"[memory] attest failed: {error}", flush=True)

    def start_attempt(self, session, spec, action, *, credentials=None, text=None,
                      steps=None, expected=None, plan=None, reset=(), request_id=None, _create=False):
        """Only trusted Python callers supply a plan. Never resolve one from session JSON."""
        self.require_tasks()
        if plan is None:
            if request_id is not None or _create or reset or session.spec.get("kind")=="memory-task" or spec.get("kind")=="memory-task":
                raise ConflictError("missing host plan")
            return self._prepare_attempt(session,spec,action,credentials=credentials,text=text,
                                         steps=steps,expected=expected)
        from backend.memory.session_tasks import SPEC
        with self._persistence:
            if (session.spec!=SPEC or spec!=SPEC or credentials is not None or text is not None
                    or steps is not None or mode(self._db)!="p1" or self.memory_mode!="p1"
                    or (_create and (action!="new" or session in self.sessions))
                    or (not _create and session not in self.sessions)
                    or (action=="new" and expected is not None)):
                raise ConflictError("invalid task session")
            service = RunService(Store(self.path),self.memory_project)
            manifest = plan.steps(self.memory_project)
            reset = tuple(reset)
            launch = lifecycle.Launch.task(self.memory_project,request_id,session,action,
                                           manifest,expected,reset,_create,plan.report_json)
            prior = launch.lookup(service.store,self.memory_project)
            if prior:
                if not _create and session.state.get("session_run")!=prior:
                    raise ConflictError("task superseded")
                return prior
            if session.is_running() or getattr(session,"_host_stop",None) is not None:
                raise ConflictError("task already running")
            uncertain = set()
            if action=="resume":
                parent = session.state.get("session_run")
                if not parent:
                    raise ConflictError("missing task history")
                version,state = service.snapshot(lifecycle.write(),parent)
                if tuple(p.step for p in state.progress)!=manifest:
                    raise ConflictError("changed task plan requires retry")
                uncertain = {p.step.key for p in state.resume(manifest,()).progress if p.status=="review"}
                if expected is None:
                    expected = (parent,version)
            if set(reset)!=uncertain or len(reset)!=len(uncertain):
                raise ConflictError("reconcile all uncertain nodes")
            cancel = threading.Event()
            rid = self._prepare_attempt(session,spec,action,steps=manifest,expected=expected,launch=launch)
            if _create:
                self.sessions.append(session)
                self.active = session
            session.task_answers = {}
            session._delivered = None
            session._host_stop = cancel
            session.state.update(status="running",done=False)
        try:
            self.save()
            version,answers = plan.execute(service,rid,reset,cancel)
            with self._persistence:
                if cancel.is_set() or mode(self._db)!="p1":
                    raise ConflictError("task cancelled")
                try:
                    service.finish(lifecycle.write(),rid,version,"completed")
                except Exception:
                    # Lost acknowledgment after COMMIT. Never repeat the close or model calls.
                    if self._task_status(session,rid)!="completed":
                        raise
                session._delivered = (rid,dict(answers))
                session.task_answers = answers
                session.state.update(status="completed",done=True,replies=len(answers))
                return rid
        except BaseException:
            with self._persistence:
                if self._task_status(session,rid)=="running":
                    service.recover_orphans(lifecycle.write(),(rid,))
                session.state.update(status=self._task_status(session,rid),done=True)
            raise
        finally:
            with self._persistence:
                session._host_stop = None
                self.save()

    def _prepare_attempt(self, session, spec, action, *, credentials=None, text=None,
                         steps=None, expected=None, launch=None):
        """Trusted host only. No archived text or artifact payload enters the worker."""
        with self._persistence:
            if (self.memory_mode!="p1" or (session not in self.sessions and not (launch and launch.create))
                    or session.category=="preference-review" or session.is_running()
                    or (session._proc and session._proc.is_alive())):
                raise ConflictError("session unavailable")
            if action!="new" and session.state["status"]=="preparing":
                raise ConflictError("session is preparing")
            if action=="new" and session.state["status"]!="preparing":
                raise ConflictError("expected a pending session")
            clean = db.session_spec(spec)
            clean.pop("prior_attempts",None)
            if action!="new":
                if "base_context" in session.state:
                    if session.state["base_context"] is None:
                        clean.pop("context",None)
                    else:
                        clean["context"] = session.state["base_context"]
                else:
                    clean = lifecycle.original(clean)
            base_context = clean.get("context")
            if credentials is None and not launch:
                credentials = session.platform_credentials(clean)
            if text and action=="resume":
                clean["context"] = (str(clean.get("context") or "")+"\n\n[用户补充] "+text).strip()
            self.load_transcript(session)
            if session._proc:
                session.drain()
            if action!="new" and expected is not None:
                if not session.state.get("session_run") or expected[0]!=session.state["session_run"]:
                    raise ConflictError("session changed")
            new = copy(session)
            if action=="new":
                new.spec = clean
                new.state = dict(session.state)
            else:
                new.reset(clean)
                if text and action=="resume":
                    new.record_input(text)
                    new.state["messages"].append({"from":"你","to":"团队","kind":"user",
                                                  "node":None,"text":text})
            new.state["base_context"] = base_context
            # Determine the run manifest and which memory wave to open:
            #   - team/ctf2 -> one step per active role kind + a multi-node team wave.
            #   - single-agent solve (new, a real challenge reference) -> SOLVE_STEPS + wave.
            #   - lifecycle tests (empty/custom specs) -> DEFAULT or their own steps, no wave.
            # resume/retry reuse the parent manifest via transition (steps stays None).
            is_team = bool(clean.get("team") or clean.get("ctf2_token"))
            solve_spec = bool(clean.get("name") or clean.get("targets") or clean.get("urls")
                              or clean.get("description")) and not is_team
            manifest = steps
            team_wave = None
            solve_wave = False
            if launch is None and steps is None:
                if is_team:
                    from backend.memory.team_wave import team_steps
                    category = clean.get("category") or session.category
                    roles = team_steps(clean.get("team") or [], category)
                    if roles:
                        manifest = roles
                        team_wave = (clean.get("team") or [], category)
                elif solve_spec:
                    if action == "new":
                        manifest = lifecycle.SOLVE_STEPS
                    solve_wave = True
            try:
                rid = lifecycle.transition(self.path,self.memory_project,session,new,action,manifest,expected,launch=launch)
            except (sqlite3.Error,TimeoutError,KeyError,ValueError) as exc:
                rid = launch.lookup(Store(self.path),self.memory_project) if launch else None
                if not rid or self._task_status(session,rid)!="running":
                    raise ConflictError("checkpoint or archive unavailable") from exc
                new.state.update(session_run=rid,status="preparing",done=False)
            session.__dict__.update(vars(new))
            session._stale_env = False
            if launch:
                return rid
            # The real Session.start opens the wave only when it actually spawns a worker
            # (tests mock start(), so they never do).
            session._solve_wave = (Store(self.path), self.memory_project) if solve_wave else None
            session._team_wave = (Store(self.path), self.memory_project, *team_wave) if team_wave else None
            try:
                self.require_tasks()
                session.start(credentials=credentials)
            except BaseException:
                if session._proc is not None and session._proc.pid is None:
                    session._proc = None
                session.state.update(status="error",done=True,error="启动失败，已保留上一轮归档")
                self.save()
                raise
            self.save()
            return rid

    def rename(self, session: Session, title: str) -> None:
        title = title.strip()
        if title:
            session.title = title
            self.save()

    def stop(self, session: Session) -> None:
        with self._persistence:
            session.stop()
            if session.state["done"]:
                session.seal_memory(Store(self.path), self.memory_project)
            self.save()

    def stop_all(self) -> None:
        """Stop every running session (used on shutdown to avoid orphaned workers)."""
        for session in self.sessions:
            if session.is_running():
                session.stop()
        self.save()

    def check_deletable(self, sessions) -> None:
        for session in sessions:
            if session not in self.sessions or getattr(session,"_host_stop",None) is not None:
                raise ConflictError("session missing or busy")
            closed_runs(self._db,self.memory_project,session.id)

    def delete_many(self, sessions, *, folder=None) -> None:
        with self._persistence:
            self._delete_many(tuple(dict.fromkeys(sessions)),folder)

    def _delete_many(self, sessions, folder):
        self.check_deletable(sessions)
        for session in sessions:
            if session.is_running():
                session.stop()
        try:
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                for session in sessions:
                    erase(self._db,self.memory_project,session.id)
                if folder is not None:
                    self._db.execute("DELETE FROM folders WHERE name=?",(folder,))
        except sqlite3.IntegrityError as exc:
            raise ConflictError("session cleanup blocked") from exc
        for session in sessions:
            self.sessions.remove(session)
            if self.active is session:
                self.active = None
        if folder is not None:
            self.folders.remove(folder)
            self._saved_folders.discard(folder)

    def delete(self, session: Session) -> None:
        self.delete_many((session,))

    def add_failed(self, challenge_id: str, direction: str | None = None) -> None:
        """Persist a challenge the agent failed to solve so autosolve skips it next time."""
        self._db.execute(
            "INSERT OR REPLACE INTO failed_challenges (challenge_id, direction, ts) VALUES (?,?,?)",
            (str(challenge_id), direction, time.time()),
        )
        self._db.commit()

    def remove_failed(self, challenge_id: str) -> None:
        """Un-blacklist a challenge (e.g. it was solved on a later attempt)."""
        self._db.execute("DELETE FROM failed_challenges WHERE challenge_id=?", (str(challenge_id),))
        self._db.commit()

    def failed_ids(self) -> set[str]:
        return {r[0] for r in self._db.execute("SELECT challenge_id FROM failed_challenges")}

    def solved_ids(self) -> set[str]:
        """本地已解出的题的 challenge_id，取题时跳过，避免重复解同一道题。

        challenge_id 在打题模式下由 ctf2 角色写入 state（status 事件）；retry 时也
        会写进 spec。两者都读，优先 state。
        """
        ids: set[str] = set()
        for s in self.sessions:
            if s.state.get("status") != "solved":
                continue
            cid = s.state.get("challenge_id") or s.spec.get("challenge_id")
            if cid:
                ids.add(str(cid))
        return ids

    def clear_failed(self) -> None:
        self._db.execute("DELETE FROM failed_challenges")
        self._db.commit()

    def _remember(self, session: "Session") -> None:
        """Drop a solved challenge's stale failed-blacklist entry (it's no longer
        something to skip). Legacy writeup recording has been retired."""
        if session.state.get("status") != "solved":
            return
        cid = session.state.get("challenge_id") or (session.spec or {}).get("challenge_id")
        if cid:
            self.remove_failed(cid)

    def memory_count(self) -> int:
        if self.memory_mode == "p1":
            return active_count(self._db, self.memory_project)
        return 0

    def drain_all(self) -> None:
        with self._persistence:
            self._drain_all()

    def _drain_all(self) -> None:
        dirty = False
        finalized = False
        finalized_sessions = []
        for session in self.sessions:
            was_done = session.state["done"]
            if session.drain():
                dirty = True
            if (not session.state["done"] and session._proc is not None
                    and session._proc.exitcode is not None):
                session.drain()
                if not session.state["done"]:
                    session._proc.join(timeout=0)
                    session.state.update(status="cancelled", done=True,
                                         error="进程中断，未确认进度待核对")
            if not was_done and session.state["done"]:
                dirty = True
                finalized = True
                finalized_sessions.append(session)
                # Seal the P1 solve wave FIRST (its retrieval views are frozen at the
                # open-wave snapshot, so publishing observations must precede any step
                # advance), THEN advance the reported steps, THEN lifecycle.close.
                session.seal_memory(Store(self.path), self.memory_project)
                self._confirm_steps(session)
                # 解出的题：题解进记忆池、failed 黑名单条目清掉（下次取题不再误跳）。
                self._remember(session)
        # Persist the finalized transcript/status immediately; persist live progress on a
        # throttle so the console shows ongoing work without a full upsert every 0.5s.
        now = time.time()
        if finalized or (dirty and now - self._last_save >= 2.0):
            self.save()
            self._last_save = now
        # Attest the harvest's proposals AFTER lifecycle.close (the proposals are
        # published and the run is final).
        for session in finalized_sessions:
            self._attest_proposals(session)

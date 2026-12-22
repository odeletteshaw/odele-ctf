"""Parent-side session management. Each Session is a challenge solve running in its own
subprocess; the manager spawns them, drains their event queues, and aggregates state so
the view can render a conversation and a rich status panel per session.

Sessions are persisted to SQLite (~/.odele-ctf/sessions.db). Only session metadata is
loaded at startup; transcripts are loaded lazily on selection and saved incrementally,
so a long history no longer forces an 8 MB JSON file to be read and rewritten on every
change."""

import itertools
import json
import multiprocessing as mp
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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


def _memory_row(row: tuple) -> dict[str, Any]:
    return {"id": row[0], "category": row[1], "title": row[2], "content": row[3],
            "source": row[4], "created_at": row[5]}


class Session:
    _ids = itertools.count(1)

    def __init__(self, spec: dict[str, Any], title: str, category: str,
                 folder: str | None = None, inherit: "Session | None" = None) -> None:
        self.id = next(Session._ids)
        self.spec = db.session_spec(spec)
        self.category = category
        self.title = title
        self.folder = folder
        self.events: Any = _CTX.Queue()
        self._guidance: Any = _CTX.Queue()
        self._approvals: Any = _CTX.Queue()
        self._replies: Any = _CTX.Queue()
        self._proc: Any = None  # created in start()
        self.started_at: float | None = None
        self.created_at: float | None = time.time()
        self.updated_at: float | None = self.created_at
        self.transcript: list[dict[str, Any]] = []
        self._loaded = True  # transcript is fully in memory (False for restored sessions)
        self._stale_env = False  # set when restored mid-run: may hold an un-cleaned container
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

    @staticmethod
    def platform_credentials(spec: dict) -> dict:
        if "ctf2_token_ref" not in spec and "token_refs" not in spec:
            return {}
        from backend.settings import settings

        return TokenPool(settings.tokens()).for_worker(spec)

    def start(self, *, credentials: dict | None = None) -> None:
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
        self._proc = _CTX.Process(
            target=worker_main,
            args=(worker_spec, self.events, self._guidance, self._approvals, self._replies),
            daemon=True,
        )
        self.started_at = time.time()
        self.state["status"] = "running"
        self._proc.start()

    def stop(self) -> None:
        """Interrupt the running solve by terminating its subprocess."""
        if self._proc and self._proc.is_alive():
            self._proc.terminate()
            self._proc.join(timeout=3)
            if self._proc.is_alive():
                self._proc.kill()
        self.state["status"] = "cancelled"
        self.state["done"] = True

    def record_input(self, text: str) -> None:
        """Keep original user entries independently of the rolling chat window."""
        self.state.setdefault("review_inputs", []).append(text)

    def reset(self, spec: dict[str, Any]) -> None:
        """Reuse this session (keeping its id) for a fresh attempt with a new spec."""
        # Display-only history stays in session state, outside the worker spec.
        history = self.state.get("reviews", [])
        history.append({
            "status": self.state["status"],
            "error": self.state.get("error"),
            "inputs": self.state.get("review_inputs", []),
            "writeup": self.state.get("writeup", ""),
            "summaries": self.state.get("review_summaries", []),
        })
        self.spec = db.session_spec(spec)
        self.events = _CTX.Queue()
        self._guidance = _CTX.Queue()
        self._approvals = _CTX.Queue()
        self._replies = _CTX.Queue()
        self._proc = None
        self.started_at = None
        self.transcript = []
        self._loaded = True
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
        return self.state["status"] == "running" and not self.state["done"]

    def drain(self) -> list[dict[str, Any]]:
        """Pull all pending events from the subprocess; update state and transcript."""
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
                continue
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
            # The worker's "why" (crash traceback, or "no verifiable flag") is the
            # failure reason shown in the detail panel; keep it even though status
            # changes (e.g. done → failed) are overwritten later by the controller.
            if event.get("error"):
                self.state["error"] = event["error"]
        elif kind == "writeup":
            self.state["writeup"] = event.get("text", "")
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

    @classmethod
    def from_row(cls, row: tuple) -> "Session":
        """Rebuild a session from a metadata row (no transcript)."""
        s = cls.__new__(cls)
        s.id, s.category, s.title, s.folder, _status, _flag, spec, state, created_at, updated_at = row
        s.spec = db.session_spec(json.loads(spec)) if spec else {}
        s.title = s.title or "session"
        s.events = None
        s._guidance = None
        s._approvals = None
        s._replies = None
        s._proc = None
        s.started_at = None
        s.created_at = created_at
        s.updated_at = updated_at if updated_at is not None else created_at
        s.transcript = []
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
        if s.state.get("status") in ("running", "preparing"):
            s.state["status"] = "cancelled"
            s.state["done"] = True
            s._stale_env = True  # 上次运行遗留：可能有未清理的容器环境
        return s


class Manager:
    """Holds the open sessions, their folders, and which session is active."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else db.DEFAULT_PATH
        self._db = db.connect(self.path)
        try:
            self.sessions: list[Session] = []
            self.folders: list[str] = []
            self.active: Session | None = None
            self._last_save = 0.0  # throttle live transcript persistence
            self._load()
        except BaseException:
            self._db.close()
            raise

    def close(self) -> None:
        self._db.close()

    def _load(self) -> None:
        self.folders = [r[0] for r in self._db.execute("SELECT name FROM folders")]
        rows = self._db.execute(
            "SELECT id, category, title, folder, status, flag, spec, state, created_at, updated_at "
            "FROM sessions ORDER BY id"
        ).fetchall()
        for row in rows:
            try:
                self.sessions.append(Session.from_row(row))
            except Exception:
                continue
        if self.sessions:
            Session._ids = itertools.count(max(s.id for s in self.sessions) + 1)
        # 恢复自 running 的 session 状态已改为 cancelled，立即持久化，避免重启后数据库仍显示 running
        if any(getattr(s, "_stale_env", False) for s in self.sessions):
            self.save()

    def load_transcript(self, session: Session) -> list[dict[str, Any]]:
        """Load a restored session's transcript from the DB on first selection."""
        if session._loaded:
            return session.transcript
        row = self._db.execute(
            "SELECT transcript FROM sessions WHERE id=?", (session.id,)
        ).fetchone()
        if row and row[0]:
            session.transcript = json.loads(row[0])
        session._loaded = True
        return session.transcript

    def save(self) -> None:
        """Persist sessions and folders incrementally (upsert, no full-file rewrite)."""
        for s in self.sessions:
            if s._loaded:
                # save() is only reached on real changes (drain throttle / finalize /
                # explicit actions), so "now" is the session's last update time.
                s.updated_at = time.time()
                self._db.execute(
                    "INSERT OR REPLACE INTO sessions "
                    "(id, category, title, folder, status, flag, spec, state, transcript, "
                    " created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (s.id, s.category, s.title, s.folder,
                     s.state.get("status"), s.state.get("flag"),
                     json.dumps(db.session_spec(s.spec), ensure_ascii=False),
                     json.dumps(s.state, ensure_ascii=False),
                     json.dumps(s.transcript, ensure_ascii=False),
                     s.created_at, s.updated_at),
                )
            else:
                # Never clobber a transcript we haven't loaded into memory yet; also leave
                # updated_at untouched so a mere restore/startup pass doesn't reorder rows.
                self._db.execute(
                    "UPDATE sessions SET category=?, title=?, folder=?, status=?, flag=?, "
                    "spec=?, state=? WHERE id=?",
                    (s.category, s.title, s.folder,
                     s.state.get("status"), s.state.get("flag"),
                     json.dumps(db.session_spec(s.spec), ensure_ascii=False),
                     json.dumps(s.state, ensure_ascii=False), s.id),
                )
        self._db.execute("DELETE FROM folders")
        self._db.executemany(
            "INSERT OR IGNORE INTO folders (name) VALUES (?)", [(f,) for f in self.folders]
        )
        self._db.commit()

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
        self.folders.remove(name)
        doomed = [s for s in self.sessions if s.folder == name]
        for s in doomed:
            if s.is_running():
                s.stop()
            if s in self.sessions:
                self.sessions.remove(s)
            if self.active is s:
                self.active = None
            self._db.execute("DELETE FROM sessions WHERE id=?", (s.id,))
        self.save()

    def new_session(self, spec: dict[str, Any], title: str, category: str,
                    folder: str | None = None, inherit: Session | None = None) -> Session:
        session = Session(spec, title, category, folder=folder, inherit=inherit)
        session.start()
        self.sessions.append(session)
        self.active = session
        self.save()
        return session

    def new_pending_session(self, spec: dict[str, Any], title: str, category: str,
                            folder: str | None = None) -> Session:
        """Create a placeholder session that is visible but not yet solving; its spec can be
        filled in and started later with start_solve()."""
        session = Session(spec, title, category, folder=folder)
        session.state["status"] = "preparing"
        self.sessions.append(session)
        self.active = session
        self.save()
        return session

    def start_pending_session(self, session: Session, spec: dict[str, Any]) -> None:
        """Give a placeholder session its real spec and start solving it."""
        clean = db.session_spec(spec)
        credentials = session.platform_credentials(clean)
        session.spec = clean
        session.start(credentials=credentials)
        self.save()

    def rename(self, session: Session, title: str) -> None:
        title = title.strip()
        if title:
            session.title = title
            self.save()

    def stop(self, session: Session) -> None:
        session.stop()
        self.save()

    def stop_all(self) -> None:
        """Stop every running session (used on shutdown to avoid orphaned workers)."""
        for session in self.sessions:
            if session.is_running():
                session.stop()
        self.save()

    def delete(self, session: Session) -> None:
        """Remove a session and its subprocess; stops it first if still running."""
        if session.is_running():
            session.stop()
        if session in self.sessions:
            self.sessions.remove(session)
        if self.active is session:
            self.active = None
        self._db.execute("DELETE FROM sessions WHERE id=?", (session.id,))
        self.save()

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

    def add_memory(self, category: str, title: str, content: str,
                   source: str = "solve") -> None:
        """Append a retrievable memory (a solved challenge's writeup, a failure note, ...)."""
        self._db.execute(
            "INSERT INTO memories (category, title, content, source, created_at) "
            "VALUES (?,?,?,?,?)",
            (category, title, content, source, time.time()),
        )
        self._db.commit()

    def _remember(self, session: "Session") -> None:
        """Record a solved challenge's writeup into the memory pool for future reuse, and
        drop its stale failed-blacklist entry (it's no longer something to skip)."""
        if session.state.get("status") != "solved":
            return
        writeup = (session.state.get("writeup") or "").strip()
        title = (session.title or "").strip()
        if writeup or title:
            content = f"题目: {title}\n方向: {session.category}\n\n{writeup}".strip()
            try:
                self.add_memory(session.category, title, content, "solve")
            except Exception as e:
                print(f"[memory] {e}")
        cid = session.state.get("challenge_id") or (session.spec or {}).get("challenge_id")
        if cid:
            self.remove_failed(cid)

    def list_memories(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self._db.execute(
            "SELECT id, category, title, content, source, created_at "
            "FROM memories ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [_memory_row(r) for r in rows]

    def search_memories(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        q = query.lower().strip()
        if not q:
            return []
        rows = self._db.execute(
            "SELECT id, category, title, content, source, created_at "
            "FROM memories WHERE lower(title || ' ' || content) LIKE ? "
            "ORDER BY id DESC LIMIT ?", (f"%{q}%", limit)
        ).fetchall()
        return [_memory_row(r) for r in rows]

    def drain_all(self) -> None:
        dirty = False
        finalized = False
        for session in self.sessions:
            was_done = session.state["done"]
            if session.drain():
                dirty = True
            if not was_done and session.state["done"]:
                dirty = True
                finalized = True
                # 解出的题：题解进记忆池、failed 黑名单条目清掉（下次取题不再误跳）。
                self._remember(session)
        # Persist the finalized transcript/status immediately; persist live progress on a
        # throttle so the console shows ongoing work without a full upsert every 0.5s.
        now = time.time()
        if finalized or (dirty and now - self._last_save >= 2.0):
            self.save()
            self._last_save = now

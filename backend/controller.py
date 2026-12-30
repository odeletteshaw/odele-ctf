"""Backend orchestration: autosolve + session actions + retry, framework-agnostic.

The FastAPI app (backend.app) drives this single Controller, so the
agent logic lives in exactly one place. No UI imports here — user-facing confirmations
are the caller's job; this class just does the work and notifies listeners on change.
"""

import concurrent.futures
from functools import wraps
import threading
import time
from typing import Any, Callable

from backend.manager import Manager, Session
from backend.memory.contracts import ConflictError
from backend.platform import PlatformClient, list_tokens
from backend.settings import mask_secret, settings
from backend.team import load_team
from backend.session_tokens import MissingSessionToken, TokenPool, token_ref

FAILED_STATUSES = ("failed", "error", "cancelled")


def _serialized(action):
    """Serialize console mutations with queue draining and checkpoint writes."""
    @wraps(action)
    def locked(self, *args, **kwargs):
        with self.manager._persistence:
            return action(self, *args, **kwargs)
    return locked


def _retry_recap(session: "Session") -> str:
    """重试 / 继续解题时带入的上一轮复盘：上次结果与失败原因、解题复盘（题解 + 角色总结）、
    用户给过的全部题解与提示。让团队接着上次进度走，而不是从零重走已试过的死路。
    返回空串表示没有可带入的内容。"""
    attempts: list[dict[str, Any]] = list(session.state.get("reviews") or [])
    # 当前这一轮还没进 reviews（reset 前仍在 state 里），补成同构的一条 attempt。
    current = {
        "status": session.state.get("status"),
        "error": session.state.get("error"),
        "inputs": list(session.state.get("review_inputs") or []),
        "writeup": session.state.get("writeup") or "",
        "summaries": list(session.state.get("review_summaries") or []),
    }
    attempts.append(current)
    attempts = [
        a for a in attempts
        if a.get("error") or (a.get("writeup") or "").strip()
        or (a.get("inputs")) or (a.get("summaries"))
        or a.get("status") not in (None, "idle", "preparing", "running")
    ]
    if not attempts:
        return ""

    # 用户题解/提示：跨所有轮次去重聚合（用户给过的每一句都要带到下一轮），
    # 再并入当前一轮通话里用户直接发来的文本（guidance / ask_user 回复）。
    user_notes: list[str] = []
    seen: set[str] = set()

    def _add_note(text: Any) -> None:
        text = str(text or "").strip()
        if text and text not in seen:
            seen.add(text)
            user_notes.append(text)

    for a in attempts:
        for text in a.get("inputs") or []:
            _add_note(text)
    for m in session.state.get("messages") or []:
        if m.get("from") == "你":
            _add_note(m.get("text"))

    last = attempts[-1]
    lines: list[str] = [
        "[上一轮复盘 —— 自动带入，供本轮接着解，不要重走已试过的死路]",
    ]
    status = last.get("status") or "?"
    error = str(last.get("error") or "").strip()
    lines.append(f"上次结果：{status}" + (f"；失败原因：{error}" if error else ""))

    summaries: list[str] = []
    for a in attempts:
        for r in a.get("summaries") or []:
            if isinstance(r, dict):
                text = str(r.get("summary") or "").strip()
                name = r.get("name") or r.get("role")
                if text:
                    summaries.append((f"- {name}: {text}" if name else f"- {text}")[:300])
            elif str(r or "").strip():
                summaries.append(f"- {str(r).strip()}"[:300])
    if summaries:
        lines.append("\n角色总结（关键发现与卡点）：")
        lines.extend(summaries[-12:])

    writeup = (last.get("writeup") or "").strip()
    if writeup:
        lines.append("\n上次题解 / 复盘：")
        lines.append(writeup[:2000])

    if user_notes:
        lines.append("\n用户给过的所有题解与提示（是线索，不是结果，仍需用工具复现）：")
        for note in user_notes[-20:]:
            lines.append(f"- {note[:500]}")
    return "\n".join(lines)


class Controller:
    def __init__(self, manager: Manager) -> None:
        self.manager = manager
        self._auto_slots: list[dict[str, Any]] = []
        self._version = 0
        self._listeners: list[Callable[[], None]] = []
        self._target_gone_retries: dict[int, int] = {}
        self._quota_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._quota_lock = threading.Lock()
        if manager.memory_mode in ("legacy","p1"):
            self._cleanup_stale_envs()

    # ---- change notification ---------------------------------------------
    def on_change(self, cb: Callable[[], None]) -> None:
        self._listeners.append(cb)

    def _bump(self) -> None:
        self._version += 1
        for cb in self._listeners:
            try:
                cb()
            except Exception:
                pass

    @property
    def version(self) -> int:
        return self._version

    # ---- state queries ----------------------------------------------------
    def list_sessions(self) -> list[Session]:
        return self.manager.sessions

    def get_session(self, session_id: int) -> Session | None:
        for s in self.manager.sessions:
            if s.id == session_id:
                self.manager.load_transcript(s)
                return s
        return None

    def is_autosolving(self) -> bool:
        return any(s["running"] for s in self._auto_slots)

    # ---- actions ----------------------------------------------------------
    def _busy_token_indices(self, tokens=None) -> set[int]:
        """token 占用中 = 有 running session 正在用它，或某个打题槽已占用它
        （同一 agent 环境配额共享）。"""
        pool = TokenPool(settings.tokens() if tokens is None else tokens)
        busy: set[int] = set()
        for s in self.manager.sessions:
            if s.is_running():
                spec = s.spec or {}
                index = (pool.index(spec["ctf2_token_ref"]) if "ctf2_token_ref" in spec
                         else spec.get("token_index"))
                if index is not None:
                    busy.add(index)
        for slot in self._auto_slots:
            if slot["running"]:
                index = pool.index(token_ref(slot["token"]))
                if index is not None:
                    busy.add(index)
        return busy

    def _pick_free_token(self, busy: set[int]) -> int:
        """选一个空闲 token；全忙则轮转回第一个。"""
        tokens = list_tokens()
        for i in range(len(tokens)):
            if i not in busy:
                return i
        return 0

    def invalidate_quotas(self) -> None:
        # Detach the old cache so in-flight requests cannot repopulate it.
        with self._quota_lock:
            self._quota_cache = {}

    def token_statuses(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        """Cache successful whoami replies by account, never by display position."""
        with self._quota_lock:
            tokens = list_tokens()
            refs = [token_ref(t) for t in tokens]
            now = time.monotonic()
            cache = {} if refresh else {
                ref: self._quota_cache[ref] for ref in refs
                if ref in self._quota_cache and now - self._quota_cache[ref][0] < 30
            }
            self._quota_cache = cache

        def fetch(token):
            try:
                client = PlatformClient(token=token)
                try:
                    return client.whoami().get("quotas") or {}
                finally:
                    client.close()
            except Exception:
                return {}

        missing = {ref: token for ref, token in zip(refs, tokens) if ref not in cache}
        if missing:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(missing)) as pool:
                results = list(pool.map(fetch, missing.values()))
            with self._quota_lock:
                for ref, quota in zip(missing, results):
                    if quota:
                        cache[ref] = (time.monotonic(), quota)

        busy = self._busy_token_indices(tokens)
        out: list[dict[str, Any]] = []
        for i, t in enumerate(tokens):
            q = cache[refs[i]][1] if refs[i] in cache else {}
            max_env = q.get("max_environments")
            active_env = q.get("active_environments")
            quota_full = bool(max_env is not None and (active_env or 0) >= max_env)
            out.append({
                "index": i,
                "hint": mask_secret(t),
                "busy": i in busy,
                "active_environments": active_env,
                "max_environments": max_env,
                "quota_full": quota_full,
                "usable": (i not in busy) and not quota_full,
            })
        return out

    @_serialized
    def start_autosolve(self, directions: list[str], maxn: int, diff: str | None,
                        token_indices: list[int] | None = None) -> str | None:
        """Start autosolve. 不同方向可同时打题：只在已有的 running 槽上叠加新方向，
        不重置现有槽。用户传 token_indices 时严格使用选中的 token（忙则报错，不自动回退
        到 0-2）；不传时自动选一个空闲 token。"""
        self.manager.require_tasks()
        tokens = list_tokens()
        if not tokens:
            return "没有 token（在配置页添加 CTF2 agent token）"
        busy = self._busy_token_indices()
        active_dirs = {s["direction"] for s in self._auto_slots if s["running"]}
        dup = [d for d in directions if d in active_dirs]
        if dup:
            return f"方向已在打题中：{', '.join(dup)}"
        preferred: list[int] = []
        for index in token_indices or []:
            if isinstance(index, int) and 0 <= index < len(tokens) and index not in preferred:
                preferred.append(index)
        persisted_failed = self.manager.failed_ids()
        for direction in directions:
            pinned = settings.direction_tokens().get(direction)
            if pinned is not None:
                # 方向绑定了固定 token：严格使用，忙则报错，忽略用户选择。
                if pinned not in busy and 0 <= pinned < len(tokens):
                    ti = pinned
                else:
                    return f"方向 {direction} 绑定的 token #{pinned} 不可用（正在使用或不存在）"
            elif preferred:
                # 用户显式选了 token：严格使用，忙则报错，不自动回退到 0-2。
                ti = next((i for i in preferred if i not in busy), None)
                if ti is None:
                    return f"所选 token 均占用中：{', '.join('#' + str(i) for i in preferred)}"
            else:
                ti = self._pick_free_token(busy)
            busy.add(ti)
            self._auto_slots.append({
                "running": True, "direction": direction, "token": tokens[ti],
                "tokens": tokens, "token_index": ti,
                "max": maxn, "difficulty": diff, "done": 0,
                "failed": set(persisted_failed),
                "current": None, "phase": "idle",
            })
        self._bump()
        return None

    @_serialized
    def stop_autosolve(self) -> None:
        for slot in self._auto_slots:
            self._cancel_slot(slot)
        self._auto_slots = []
        self._bump()

    def _cancel_slot(self, slot: dict) -> None:
        current = slot["current"]
        if current is not None and current in self.manager.sessions:
            self.stop_session(current.id)
        slot.update(running=False, phase="idle", current=None)

    @_serialized
    def stop_direction(self, direction: str) -> int:
        """停止某个方向的打题槽（不打断其它方向）。返回停掉的槽数。"""
        n = 0
        for s in self._auto_slots:
            if s["direction"] == direction and s["running"]:
                self._cancel_slot(s)
                n += 1
        self._auto_slots = [s for s in self._auto_slots if s["running"]]
        if n:
            self._bump()
        return n

    @_serialized
    def stop_session(self, session_id: int) -> None:
        s = self.get_session(session_id)
        if s:
            s.target_gone = False
        if s and s.is_running():
            self.manager.stop(s)
            self._bump()
            # 手动停止：web 题的容器环境要立刻释放，否则累积耗尽平台配额
            self._cleanup_session_env(s)

    def _cleanup_stale_envs(self) -> None:
        """释放上次运行遗留（恢复自 running/preparing）的容器环境，并兜底清掉
        终态会话里泄漏未删的容器（先 get_environment 确认泄漏再 delete，避免无脑全删）。"""
        for s in self.manager.sessions:
            if getattr(s, "_stale_env", False):
                self._cleanup_session_env(s)
        self._sweep_leaked_envs()

    @staticmethod
    def _environment(session: Session, pool: TokenPool):
        spec = session.spec or {}
        ref = session.state.get("environment_token_ref") or spec.get("ctf2_token_ref")
        token = pool.lookup(ref)
        gid = spec.get("ground_id") or session.state.get("ground_id")
        cid = spec.get("challenge_id") or session.state.get("challenge_id")
        if token and gid and cid:
            return token, gid, cid
        return None

    def _cleanup_session_env(self, session: "Session") -> None:
        env = self._environment(session, TokenPool(settings.tokens()))
        if env:
            threading.Thread(target=self._delete_ctf2_env, args=env, daemon=True).start()

    def _sweep_leaked_envs(self) -> None:
        """兜底清泄漏：终态（非 running）ctf2 会话里可能残留未删容器（release 失败/被打断）。
        单后台线程按序 read→delete 并限速，避免并发 delete 打爆写限流；只扫最近 24h 内的会话
        （更早的环境早该自动过期）。"""
        pool = TokenPool(settings.tokens())
        recent_cutoff = time.time() - 24 * 3600
        candidates: list[tuple[str, str, str]] = []
        seen: set[tuple[str, str, str]] = set()
        for s in self.manager.sessions:
            if s.is_running():
                continue
            if (s.updated_at or 0) < recent_cutoff:
                continue
            key = self._environment(s, pool)
            if not key or key in seen:
                continue
            seen.add(key)
            candidates.append(key)
        if candidates:
            threading.Thread(target=self._sweep_candidates, args=(candidates,), daemon=True).start()

    def _sweep_candidates(self, candidates: list[tuple[str, str, str]]) -> None:
        for token, gid, cid in candidates:
            try:
                client = PlatformClient(token=token)
                try:
                    resp = client.get_environment(gid, cid)
                finally:
                    client.close()
                env = resp.get("environment", resp) if isinstance(resp, dict) else {}
                status = env.get("status")
                live = env.get("access_ready") or status not in (None, "none", "deleted", "deleting", "failed")
                if not live:
                    continue
                self._delete_ctf2_env(token, gid, cid)
            except Exception as e:
                print(f"[env] sweep {cid[:8]}: {e}")
            time.sleep(0.6)

    def _delete_ctf2_env(self, token: str, gid: str, cid: str) -> None:
        try:
            client = PlatformClient(token=token)
            try:
                client.delete_environment(gid, cid)
            finally:
                client.close()
        except Exception as e:
            print(f"[env] release {cid}: {e}")

    def release_all_envs(self) -> int:
        """释放所有非 running 的 ctf2 打题会话的容器环境（清泄漏存量 + 兜底）。"""
        pool = TokenPool(settings.tokens())
        n = 0
        for s in self.manager.sessions:
            if s.is_running():
                continue
            env = self._environment(s, pool)
            if env:
                self._delete_ctf2_env(*env)
                n += 1
        return n

    def set_writeup(self, session_id: int, text: str) -> bool:
        session = self.get_session(session_id)
        if session is None:
            return False
        session.state["writeup"] = text
        session.record_input(text)
        self.manager.save()
        self._bump()
        return True

    @_serialized
    def guidance_session(self, session_id: int, text: str, *, expected=None) -> bool:
        self.manager.require_tasks()
        session = self.get_session(session_id)
        if session is None:
            return False
        text = text.strip()
        if not text:
            return False
        if expected is not None and expected[0]!=session.state.get("session_run"):
            raise ConflictError("stale session")
        if session.is_running():
            # Live run: inject as supervisor guidance the worker will pick up.
            session.send_guidance(text)
            session.record_input(text)
            session.state.setdefault("messages", []).append({
                "from": "你", "to": "团队", "kind": "user", "node": None, "text": text,
            })
            session.state["messages"] = session.state["messages"][-200:]
            self.manager.save()
            self._bump()
            return True
        # Finished run: the worker is gone, so a message can't reach it. Treat it as "here's
        # a writeup/hint, keep going" — re-launch the solve with the user's info appended as
        # context so the team replans from it (and still reproduces the flag with its tools).
        spec = dict(session.spec or {})
        if self.manager.memory_mode=="p1":
            self.manager.start_attempt(session,spec,"resume",text=text,expected=expected)
            self._bump()
            return True
        if session.state.get("session_run"):
            return False
        prior = str(spec.get("context") or "")
        spec["context"] = (prior + "\n\n" if prior else "") + f"[用户补充] {text}"
        spec.setdefault("team", load_team())
        # 继续解题也带上一轮复盘（解题经验 + 失败原因 + 用户给过的全部题解），避免重走死路。
        recap = _retry_recap(session)
        if recap:
            spec["prior_attempts"] = recap
        credentials = session.platform_credentials(spec)
        session.require_restartable()
        session.reset(spec)
        session.record_input(text)
        session.state.setdefault("messages", []).append({
            "from": "你", "to": "团队", "kind": "user", "node": None, "text": text,
        })
        session.start(credentials=credentials)
        self.manager.save()
        self._bump()
        return True

    def reply_session(self, session_id: int, text: str) -> bool:
        self.manager.require_tasks()
        session = self.get_session(session_id)
        if session is None:
            return False
        text = text.strip()
        if not text:
            return False
        session.reply(text)
        session.record_input(text)
        session.state.setdefault("messages", []).append({
            "from": "你", "to": "团队", "kind": "user", "node": None, "text": text,
        })
        session.state["messages"] = session.state["messages"][-200:]
        self.manager.save()
        self._bump()
        return True

    def approve_session(self, session_id: int, node: str, approved: bool) -> bool:
        """Resolve a DAG-node approval request from the console."""
        self.manager.require_tasks()
        session = self.get_session(session_id)
        if session is None:
            return False
        session.approve(node, approved)
        self._bump()
        return True

    def adopt_session(self, session_id: int, adopted: bool) -> bool:
        """真人「采用/驳回」A14 通过后的待采用候选（提交闸门）。

        采用 → 标记 solved，flag 取可信候选（工具原样打印）首个，绝不收只出现在用户
        文本里的 flag；驳回 → 丢弃候选、保留报告与 needs_human。两者都清掉
        pending_adoption。采用后若有平台提交目标，提交动作见下方的 TODO(platform) 接缝。"""
        self.manager.require_tasks()
        session = self.get_session(session_id)
        if session is None:
            return False
        pending = session.state.get("pending_adoption")
        if not pending:
            return False
        trusted = [str(f) for f in (pending.get("flags") or []) if str(f)]
        if adopted:
            if trusted:
                session.state["status"] = "solved"
                session.state["flag"] = trusted[0]
                session.state["flag_candidates"] = trusted
                session.state["error"] = None
                # TODO(platform): 采用后提交——此处为对外平台提交目标（非 ctf2 的
                # spec["platform"]）接入提交客户端的唯一接缝。当前无该平台客户端，
                # 只落状态与候选；接入时在此读取 session.spec["platform"] 并提交
                # trusted[0]，平台回 ALREADY_SOLVED/失败再回写 status 与 error。
            else:
                session.state["status"] = "needs_human"
                session.state["error"] = "采用时无可信候选 flag"
        else:
            session.state["status"] = "needs_human"
            session.state["flag"] = None
            session.state["flag_candidates"] = []
            session.state["error"] = "已驳回采用候选"
        session.state.pop("pending_adoption", None)
        session.state["done"] = True
        self.manager.save()
        self._bump()
        return True

    def delete_session(self, session_id: int) -> None:
        s = self.get_session(session_id)
        if s:
            self.manager.delete(s)
            self._bump()

    @_serialized
    def batch_delete(self, category: str, ids: list[int]) -> int:
        requested = set(ids)
        doomed = [s for s in self.manager.sessions if s.id in requested]
        if (not requested or len(doomed) != len(requested)
                or any(s.category != category or s.spec.get("manual")
                       or s.state["status"] not in FAILED_STATUSES
                       or not s.state["done"] or s.worker_alive() for s in doomed)):
            raise ConflictError("selection changed")

        self.manager.delete_many(doomed)
        self._bump()
        return len(doomed)

    @_serialized
    def retry_session(self, session_id: int, *, expected=None) -> bool:
        self.manager.require_tasks()
        s = self.get_session(session_id)
        if not s or s.category=="preference-review":
            return False
        spec = s.spec or {}
        new_spec = dict(spec)
        # ctf2 打题重试：优先重试同一道题（ctf2 重新开环境，不拿下一道新题）。
        # reset 会清空 state，所以题目 id 优先看 spec（持久），state 只在还没落进 spec 时兜底。
        cid = spec.get("challenge_id") or s.state.get("challenge_id")
        gid = spec.get("ground_id") or s.state.get("ground_id")
        if spec.get("ctf2_token_ref") and cid and gid:
            new_spec["challenge_id"] = cid
            new_spec["ground_id"] = gid
        # 重试带上一轮复盘：解题经验 + 失败原因 + 用户给过的全部题解，避免重走死路。
        if self.manager.memory_mode=="p1":
            self.manager.start_attempt(s,new_spec,"retry",expected=expected)
            self._bump()
            return True
        if s.state.get("session_run"):
            return False
        recap = _retry_recap(s)
        if recap:
            new_spec["prior_attempts"] = recap
        # 保留用户此前提供的 guidance / ask_user 回复：reset 会清空 state，
        # 重跑时不该丢掉用户给过的题解/提示。
        carry = [m for m in s.state.get("messages", []) if m.get("from") == "你"]
        credentials = s.platform_credentials(new_spec)
        s.require_restartable()
        s.reset(new_spec)
        if carry:
            s.state["messages"] = list(carry)
            for m in carry:
                if m.get("text"):
                    s.send_guidance(m["text"])
        s.start(credentials=credentials)
        self.manager.save()
        self._bump()
        return True

    def run_memory_task(self, plan, *, title="普通任务", session_id=None, action="new",
                        reset=(), expected=None, request_id=None) -> Session:
        """Synchronous trusted host entry. No model or access policy from HTTP or stored specs."""
        self.manager.require_tasks()
        from backend.memory.session_tasks import SPEC
        try:
            if action=="new":
                if session_id is not None or expected is not None or reset:
                    raise ConflictError("unexpected prior run")
                return self.manager.new_session(dict(SPEC),title,"ordinary",plan=plan,request_id=request_id)
            session = self.get_session(session_id)
            if not session or action not in ("resume","retry") or expected is None:
                raise ConflictError("expected a specific session checkpoint")
            self.manager.start_attempt(session,SPEC,action,plan=plan,reset=reset,expected=expected,request_id=request_id)
            return session
        finally:
            self._bump()

    def manual_solve(self, spec: dict, title: str) -> int:
        self.manager.require_tasks()
        spec = dict(spec)
        spec["manual"] = True  # explicit marker: filed under the 手动解题 page
        spec.setdefault("team", load_team())
        session = self.manager.new_session(spec, title, spec.get("category", "web"))
        self._bump()
        return session.id

    def config(self) -> dict:
        model = settings.model_config()
        return {
            "model": model["model"],
            "api_base": model["api_base"],
            "api_key": mask_secret(model["api_key"]) or "未设置",
            "api_timeout": model["api_timeout"],
            "token_count": len(settings.tokens()),
            "token_hints": settings.token_hints(),
            "failed_count": len(self.manager.failed_ids()),
            "memory_count": self.manager.memory_count(),
            "db_path": str(settings.path),
        }

    def platform_status(self) -> dict:
        """CTF2 Agent 身份 + 配额（whoami MCP 工具），供打题界面展示平台状态。"""
        try:
            client = PlatformClient()
            who = client.whoami()
            client.close()
        except Exception as e:
            return {"error": str(e)}
        agent = who.get("agent") or {}
        return {
            "name": agent.get("name"),
            "model_label": agent.get("model_label"),
            "status": agent.get("status"),
            "quotas": who.get("quotas") or {},
        }

    def notify_changed(self) -> None:
        """Public hook, e.g. after settings are updated through the API."""
        self._bump()

    def clear_failed(self) -> int:
        n = len(self.manager.failed_ids())
        self.manager.clear_failed()
        self._bump()
        return n

    def autosolve_slots(self) -> list[dict]:
        """Describe the active autosolve slots for the multi-agent view."""
        out = []
        for s in self._auto_slots:
            out.append({
                "direction": s["direction"],
                "token_index": s["token_index"],
                "running": s["running"],
                "phase": s["phase"],
                "done": s["done"],
                "max": s["max"],
                "current_title": s["current"].title if s["current"] else None,
            })
        return out

    # ---- driving loop (call periodically) ---------------------------------
    @_serialized
    def step(self) -> None:
        try:
            if self.manager.enforce_stop():
                self._auto_slots.clear()
                return
            self.manager.drain_all()
            self._check_target_gone()
            self._autosolve_step()
        except Exception:
            import traceback
            traceback.print_exc()

    def _check_target_gone(self) -> None:
        """实例失效（工具响应里出现 'target not found'）时，自动重新启动环境并重跑。"""
        for s in self.manager.sessions:
            # The error can arrive long before __done__, and the process may
            # still be flushing its queues after __done__. Wait for both.
            if (not s.target_gone or not s.state["done"] or s.worker_alive()
                    or s.state["status"] not in ("error", "failed", "needs_human")
                    or s.state.get("pending_adoption")):
                continue
            retries = self._target_gone_retries.get(s.id, 0)
            if retries >= 2:
                continue
            try:
                self._cleanup_session_env(s)
                if self.retry_session(s.id):
                    self._target_gone_retries[s.id] = retries + 1
            except (ConflictError, MissingSessionToken) as exc:
                s.target_gone = False
                s.state["error"] = f"自动重连未启动：{exc}"
                self.manager.save()

    def shutdown(self) -> None:
        self.stop_autosolve()
        self.manager.stop_all()

    # ---- autosolve control loop -------------------------------------------
    def _autosolve_step(self) -> None:
        for slot in list(self._auto_slots):
            if not slot["running"]:
                continue
            self._step_slot(slot)

    def _step_slot(self, slot: dict) -> None:
        if slot["phase"] == "idle":
            if slot["done"] >= slot["max"]:
                self._stop_slot(slot, f"{slot['direction']} 已完成 {slot['done']} 道")
                return
            # 打题模式：ctf2 角色在团队里拿题/开环境/提交，controller 只起一个会话。
            spec = {
                "kind": "custom",
                "category": slot["direction"],
                "ctf2_token_ref": token_ref(slot["token"]),
                "token_refs": [token_ref(t) for t in slot.get("tokens") or []],
                "token_index": slot["token_index"],
                "team": load_team(),
                "description": f"用指定 token 打 {slot['direction']} 方向的题（ctf2 角色拿题/开环境/提交）",
                # 平台 flag 前缀可能是 CTF2/flag 等变体，用通用提取器（空前缀）。
                "flag_prefix": "",
                "difficulty": slot.get("difficulty"),
                # 失败黑名单：ctf2 拿题时跳过这些反复失败/卡死的题，避免空转。
                "failed": sorted(self.manager.failed_ids()),
                # 已解黑名单：跳过本地已解出的题，避免重复解同一道题（platform 会
                # 把解过的题再塞回来，这里按 challenge_id 去重）。
                "solved": sorted(self.manager.solved_ids()),
                # 每次启动时解析当前方向绑定，持久化规格中只保留选择方式。
                "use_direction_key": True,
            }
            try:
                session = self.manager.new_session(spec, f"{slot['direction']} 打题", slot["direction"])
            except MissingSessionToken as exc:
                self._stop_slot(slot, str(exc))
                return
            slot["current"] = session
            slot["phase"] = "solving"
        elif slot["phase"] == "solving":
            session = slot["current"]
            if session is not None and session.state["done"] and not session.worker_alive():
                # 未解出（done/failed/error/cancelled）的题记入 failed 黑名单。
                cid = session.state.get("challenge_id")
                if cid and session.state.get("status") != "solved":
                    self.manager.add_failed(cid, slot["direction"])
                slot["done"] += 1
                slot["current"] = None
                slot["phase"] = "idle"

    def _stop_slot(self, slot: dict, msg: str) -> None:
        slot["running"] = False
        slot["phase"] = "idle"
        slot["current"] = None
        print(f"[autosolve:{slot['direction']}] {msg}")

"""FastAPI server for the Odele CTF console (frontend/backend split).

Exposes the session list, autosolve actions, and local configuration (platform tokens,
team mapping, model/provider settings) as REST, and pushes "changed" over WebSocket.
The heavy logic lives in backend.controller (autosolve/retry) and backend.manager
(sessions); this file is a thin HTTP layer. Configuration is stored in the DB
(backend.settings) and editable from the Settings / Team pages.

Run:  python -m backend.app        (or: uvicorn backend.app:app --reload)
"""

import asyncio
import atexit
import json
import shutil
import threading
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt

from backend.controller import Controller
from backend.memory.api import memory_router
from backend.memory.report_console import report_router
from backend.memory.contracts import ConflictError
from backend.manager import Manager, Session
from backend.settings import apply_model_settings, settings
from backend.session_tokens import MissingSessionToken
from backend.team import load_team, save_team

# `python -m backend.app` + multiprocessing `spawn` re-imports this module inside every
# worker child (as `backend.app`, __name__ != "__main__"), which would re-run the Manager's
# single-host DB lock and crash the worker. Initialize lazily: here for the `-m` entry, and
# in the lifespan for `uvicorn backend.app:app`. A worker child never serves, so it never
# calls `_init_console` and `manager` stays None.
manager: Manager | None = None
controller: Controller | None = None


def _init_console() -> None:
    global manager, controller
    if manager is not None:
        return
    manager = Manager()
    atexit.register(manager.close)
    controller = Controller(manager)
    # Stored provider settings (model / API base / key) take over from .env at startup;
    # workers spawned later inherit them through the environment.
    apply_model_settings(settings)


if __name__ == "__main__":
    _init_console()


# ---- background loop: advance the autosolve controller ---------------------
def _run_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        controller.step()
        stop.wait(0.5)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    _init_console()  # covers `uvicorn backend.app:app` (module __name__ != "__main__")
    if manager is not None:
        app.include_router(memory_router(manager))
        app.include_router(report_router(controller))
    stop = threading.Event()
    thread = threading.Thread(target=_run_loop, args=(stop,), daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        await asyncio.to_thread(thread.join)


app = FastAPI(title="Odele", lifespan=_lifespan)


@app.exception_handler(MissingSessionToken)
async def missing_session_token(request, exc):
    return JSONResponse({"error": str(exc)}, status_code=409)


@app.exception_handler(ConflictError)
async def memory_conflict(request, exc):
    return JSONResponse({"error": "会话忙、检查点不一致或归档受阻，请刷新后核对运行状态"}, status_code=409)


def _fmt_time(ts: float | None) -> str | None:
    if not ts:
        return None
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")


def session_to_dict(s: Session) -> dict:
    st = s.state
    return {
        "id": s.id,
        "title": s.title,
        "category": s.category,
        "status": st.get("status"),
        "flag": st.get("flag"),
        # Manual-solve tasks carry an explicit marker set by manual_solve; the console
        # files them on the 手动解题 page, apart from autosolve/platform sessions.
        "manual": bool((s.spec or {}).get("manual")),
        "memory_task": (s.spec or {}).get("kind")=="memory-task",
        "created_at": _fmt_time(s.created_at),
        "created_ts": s.created_at or 0,
        "updated_at": _fmt_time(s.updated_at),
        "updated_ts": s.updated_at or 0,
        "is_running": s.is_running(),
        "tool_calls": st.get("tool_calls", 0),
        "pending_approvals": sum(
            1 for a in (st.get("approvals") or []) if a.get("status") == "pending"
        ),
        "pending_mentions": sum(
            1 for m in (st.get("mentions") or []) if m.get("status") == "pending"
        ),
    }


def session_detail_to_dict(s: Session) -> dict:
    d = session_to_dict(s)
    st = s.state
    # Deliberately no transcript/thinking here: the task UI no longer renders them,
    # and a long solve can make those fields megabytes while the page polls.
    d.update({
        "replies": st.get("replies", 0),
        "paths": st.get("paths", []),
        "tools_used": st.get("tools_used", {}),
        "writeup": st.get("writeup", ""),
        "verification": st.get("verification"),
        "verification_summary": st.get("verification_summary"),
        "roles": st.get("roles", []),
        "approvals": st.get("approvals", []),
        "messages": st.get("messages", []),
        "mentions": st.get("mentions", []),
        "review": st.get("review"),
        "pending_adoption": st.get("pending_adoption"),
        "error": st.get("error"),
    })
    return d


# ---- REST ------------------------------------------------------------------
@app.get("/api/status")
def status():
    return {"is_autosolving": controller.is_autosolving(), "version": controller.version}


@app.get("/api/platform/status")
def platform_status():
    return controller.platform_status()


@app.get("/api/sessions")
def list_sessions():
    return [session_to_dict(s) for s in manager.sessions]


@app.get("/api/sessions/{session_id}")
def get_session(session_id: int, reviews: bool = False):
    s = controller.get_session(session_id)
    if s is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    with manager._persistence:
        detail = session_detail_to_dict(s)
        detail["progress"] = manager.session_progress(s,history=reviews)
        detail["isolated_retry"] = manager.memory_mode=="p1" and s.category!="preference-review"
        if reviews:
            detail["reviews"] = s.state.get("reviews", [])
    return detail


class StartAutosolve(BaseModel):
    directions: list[str]
    max: int = 3
    difficulty: str | None = None
    tokens: list[int] | None = None


@app.post("/api/autosolve/start")
def start_autosolve(body: StartAutosolve):
    err = controller.start_autosolve(body.directions, body.max, body.difficulty, body.tokens)
    if err:
        return JSONResponse({"error": err}, status_code=400)
    return {"ok": True}


@app.post("/api/autosolve/stop")
def stop_autosolve():
    controller.stop_autosolve()
    return {"ok": True}


class StopDirection(BaseModel):
    direction: str


@app.post("/api/autosolve/stop_direction")
def stop_direction(body: StopDirection):
    n = controller.stop_direction(body.direction)
    return {"stopped": n}


@app.post("/api/env/release_all")
def release_all_envs():
    n = controller.release_all_envs()
    return {"released": n}


@app.post("/api/sessions/{session_id}/stop")
def stop_session(session_id: int):
    controller.stop_session(session_id)
    return {"ok": True}


@app.post("/api/sessions/{session_id}/delete")
def delete_session(session_id: int):
    controller.delete_session(session_id)
    return {"ok": True}


@app.post("/api/sessions/{session_id}/writeup")
def set_writeup(session_id: int, body: dict):
    """Replace a task's writeup (used to backfill an older, too-short review)."""
    text = str(body.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "text is required"}, status_code=400)
    if not controller.set_writeup(session_id, text):
        return JSONResponse({"error": "session not found"}, status_code=404)
    return {"ok": True, "chars": len(text)}


def expected_checkpoint(body):
    if not body or "checkpoint" not in body:
        return None
    cp = body["checkpoint"]
    if (not isinstance(cp,dict) or not isinstance(cp.get("run_id"),str)
            or type(cp.get("version")) is not int or cp["version"]<1):
        raise ConflictError("invalid checkpoint")
    return cp["run_id"],cp["version"]


@app.post("/api/sessions/{session_id}/guidance")
def send_guidance(session_id: int, body: dict):
    text = str(body.get("text") or "")
    if not text.strip():
        return JSONResponse({"error": "text is required"}, status_code=400)
    if not controller.guidance_session(session_id, text, expected=expected_checkpoint(body)):
        return JSONResponse({"error": "session not found"}, status_code=404)
    return {"ok": True}


@app.post("/api/sessions/{session_id}/reply")
def reply_session(session_id: int, body: dict):
    text = str(body.get("text") or "")
    if not text.strip():
        return JSONResponse({"error": "text is required"}, status_code=400)
    if not controller.reply_session(session_id, text):
        return JSONResponse({"error": "session not found"}, status_code=404)
    return {"ok": True}


@app.post("/api/sessions/{session_id}/approve")
def approve_session(session_id: int, body: dict):
    node = str(body.get("node") or "").strip()
    if not node:
        return JSONResponse({"error": "node is required"}, status_code=400)
    if not controller.approve_session(session_id, node, bool(body.get("approved"))):
        return JSONResponse({"error": "not found"}, status_code=404)
    return {"ok": True}


@app.post("/api/sessions/{session_id}/adopt")
def adopt_session(session_id: int, body: dict):
    """真人采用/驳回 A14 通过后的待采用候选（提交闸门）。"""
    if not controller.adopt_session(session_id, bool(body.get("adopted"))):
        return JSONResponse({"error": "not found"}, status_code=404)
    return {"ok": True}


@app.post("/api/sessions/{session_id}/retry")
def retry_session(session_id: int, body: dict | None = None):
    ok = controller.retry_session(session_id, expected=expected_checkpoint(body))
    if not ok:
        return JSONResponse({"error": "not found"}, status_code=404)
    return {"ok": True}


class BatchDelete(BaseModel):
    category: str = Field(min_length=1)
    ids: list[StrictInt] = Field(min_length=1)


@app.post("/api/sessions/batch_delete")
def batch_delete(body: BatchDelete):
    n = controller.batch_delete(body.category, body.ids)
    return {"deleted": n}


@app.get("/api/config")
def config():
    return controller.config()


class ModelConfig(BaseModel):
    model: str | None = None
    api_base: str | None = None
    api_key: str | None = None
    api_timeout: float | None = None


@app.put("/api/config")
def update_config(body: ModelConfig):
    settings.update_model(body.model_dump())
    apply_model_settings(settings)
    controller.notify_changed()
    return controller.config()


@app.get("/api/tokens")
def list_tokens():
    return {"tokens": settings.token_hints()}


@app.get("/api/tokens/status")
def tokens_status(refresh: bool = False):
    return {"tokens": controller.token_statuses(refresh=refresh)}


@app.get("/api/direction_tokens")
def get_direction_tokens():
    return {"direction_tokens": settings.direction_tokens()}


@app.post("/api/direction_tokens")
def set_direction_tokens(body: dict):
    settings.set_direction_tokens(body.get("direction_tokens") or {})
    controller.notify_changed()
    return {"direction_tokens": settings.direction_tokens()}


@app.get("/api/llm_keys")
def get_llm_keys():
    return {"keys": settings.all_llm_key_hints(),
            "llm_key_directions": settings.llm_key_directions()}


@app.post("/api/llm_keys")
def add_llm_key(body: dict):
    key = str(body.get("key") or "").strip()
    if not key:
        return JSONResponse({"error": "key is required"}, status_code=400)
    settings.add_llm_key(key)
    controller.notify_changed()
    return {"keys": settings.all_llm_key_hints()}


@app.delete("/api/llm_keys/{index}")
def delete_llm_key(index: int):
    settings.remove_llm_key(index)
    controller.notify_changed()
    return {"keys": settings.all_llm_key_hints()}


@app.post("/api/llm_key_aliases")
def set_llm_key_aliases(body: dict):
    settings.set_llm_key_aliases(body.get("aliases") or {})
    controller.notify_changed()
    return {"keys": settings.all_llm_key_hints()}


@app.post("/api/llm_key_directions")
def set_llm_key_directions(body: dict):
    settings.set_llm_key_directions(body.get("llm_key_directions") or {})
    controller.notify_changed()
    return {"llm_key_directions": settings.llm_key_directions()}


@app.post("/api/tokens")
def add_token(body: dict):
    token = str(body.get("token") or "").strip()
    if not token:
        return JSONResponse({"error": "token is required"}, status_code=400)
    if len(settings.tokens()) >= 16:
        return JSONResponse({"error": "最多配置 16 个 token"}, status_code=400)
    settings.add_token(token)
    controller.invalidate_quotas()
    controller.notify_changed()
    return {"tokens": settings.token_hints()}


@app.delete("/api/tokens/{index}")
def delete_token(index: int):
    settings.remove_token(index)
    controller.invalidate_quotas()
    controller.notify_changed()
    return {"tokens": settings.token_hints()}


@app.post("/api/config/clear_failed")
def clear_failed():
    n = controller.clear_failed()
    return {"cleared": n}


class ManualSolveBody(BaseModel):
    spec: dict
    title: str = ""


@app.post("/api/manual")
def manual_solve(body: ManualSolveBody):
    # spec.attachments 是用户给的附件绝对路径（taskbuilder 直接读，不再上传文件）。
    spec = body.spec or {}
    title = body.title or str(spec.get("category") or "manual")
    session_id = controller.manual_solve(spec, title)
    return {"id": session_id}


@app.get("/api/autosolve/slots")
def autosolve_slots():
    return controller.autosolve_slots()


@app.get("/api/team")
def get_team():
    return {"members": load_team()}


@app.post("/api/team")
def set_team(body: dict):
    members = body.get("members")
    if not isinstance(members, list):
        return JSONResponse({"error": "members must be a list"}, status_code=400)
    saved = save_team(members)
    if not saved:
        return JSONResponse({"error": "没有有效成员（role 需为 lead/recon/expert/reporter）"},
                            status_code=400)
    controller.notify_changed()
    return {"ok": True, "count": saved}


@app.get("/api/team/skills")
def team_skills():
    from agent.skills import entries as all_entries
    from agent.skills import resolve
    by_id = {e["id"]: e["name"] for e in all_entries()}
    out = []
    for index, member in enumerate(load_team()):
        items = resolve(member.get("skills") or [])
        labels = []
        for sel in member.get("skills") or []:
            if sel.startswith("tag:"):
                labels.append({"selector": sel, "label": sel[4:], "kind": "tag"})
            else:
                labels.append({"selector": sel, "label": by_id.get(sel, sel), "kind": "skill"})
        out.append({
            "index": index,
            "id": member.get("id"),
            "role": member.get("role"),
            "name": member.get("name"),
            "description": member.get("description") or "",
            "directions": member.get("directions") or [],
            "skills": member.get("skills") or [],
            "skill_labels": labels,
            "skill_names": [item["name"] for item in items],
            "mcp": member.get("mcp") or [],
            "count": len(items),
            "entries": [
                {"index": i, "name": item["name"], "description": item["description"],
                 "kind": item["kind"], "stage": item["stage"],
                 "domain": item["domain"], "phase": item["phase"],
                 "file": item["path"].name}
                for i, item in enumerate(items)
            ],
        })
    return {"members": out}


@app.get("/api/skills/{skill_id}")
def library_skill_content(skill_id: str):
    import agent.skills as skills
    entry = next((e for e in skills.entries() if e["id"] == skill_id), None)
    if entry is None:
        return JSONResponse({"error": "skill not found"}, status_code=404)
    return {
        "id": entry["id"],
        "name": entry["name"],
        "description": entry["description"],
        "tags": entry["tags"],
        "kind": entry["kind"],
        "stage": entry["stage"],
        "domain": entry["domain"],
        "phase": entry["phase"],
        "source": entry["path"].name,
        "content": skills.read(entry),
    }


@app.get("/api/team/skills/{member_index}/{entry_index}")
def team_skill_content(member_index: int, entry_index: int):
    import agent.skills as skills
    team = load_team()
    if not (0 <= member_index < len(team)):
        return JSONResponse({"error": "member not found"}, status_code=404)
    member = team[member_index]
    items = skills.resolve(member.get("skills") or [])
    if not (0 <= entry_index < len(items)):
        return JSONResponse({"error": "skill not found"}, status_code=404)
    item = items[entry_index]
    try:
        relative = item["path"].relative_to(skills.ROOT)
    except ValueError:
        relative = item["path"].name
    return {
        "name": item["name"],
        "description": item["description"],
        "kind": item["kind"],
        "stage": item["stage"],
        "domain": item["domain"],
        "phase": item["phase"],
        "source": str(relative),
        "content": skills.read(item),
    }


@app.get("/api/team/packs")
def team_packs():
    from agent.skills import available, tags, stages, domains, phases
    return {"packs": available(), "tags": tags(),
            "stages": stages(), "domains": domains(), "phases": phases()}


# The memory/report routers are registered in _lifespan after _init_console, so a spawn
# worker child (which never serves) skips them instead of failing on the DB lock.


@app.post("/api/team/roles")
def create_team_role(body: dict):
    from backend.team import create_role
    name = str(body.get("name") or "").strip()
    if not name:
        return JSONResponse({"error": "name is required"}, status_code=400)
    skills = body.get("skills")
    if skills is not None and not isinstance(skills, list):
        return JSONResponse({"error": "skills must be a list"}, status_code=400)
    try:
        member = create_role(name, str(body.get("description") or ""), skills)
    except ValueError as error:
        return JSONResponse({"error": str(error)}, status_code=400)
    controller.notify_changed()
    return {"member": member, "members": load_team()}


@app.delete("/api/team/roles/{member_id}")
def delete_team_role(member_id: str):
    from backend.team import delete_role
    if not delete_role(member_id):
        return JSONResponse({"error": "role not found"}, status_code=404)
    controller.notify_changed()
    return {"ok": True, "members": load_team()}


# ---- WebSocket ------------------------------------------------------------
@app.websocket("/ws")
async def ws(websocket: WebSocket):
    await websocket.accept()
    last = controller.version
    try:
        while True:
            if controller.version != last:
                last = controller.version
                await websocket.send_json({"type": "changed"})
            await asyncio.sleep(0.5)
    except WebSocketDisconnect:
        pass


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8765)

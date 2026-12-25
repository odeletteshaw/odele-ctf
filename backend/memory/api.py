"""Local single-owner console. The host selects the database and project."""
from contextlib import closing, contextmanager
import sqlite3
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Path, Query
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field

from . import console, feedback as feedback_service
from .contracts import ConflictError, Proposal, Request, Write
from .database import now_ms
from .longterm import LongTerm
from .formation import Forbidden
from .repositories.base import encode
from .switch import mode
from .transaction import Store


class Operation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    operation_id: str = Field(pattern=r"^[a-zA-Z0-9_.-]{1,100}$")

    def write(self):
        return Write(uuid4().hex, now_ms()+5000, "console:"+self.operation_id)


class Change(Operation):
    expected: int = Field(ge=0)


class Window(Change):
    review_days: int = Field(default=30,ge=1,le=3650)
    valid_days: int = Field(default=90,ge=1,le=3650)


class Renewal(Window):
    verified: Literal[True]


class Supplement(Change):
    stance: Literal["support","refute"] = "support"
    source_ref: str = Field(min_length=1,max_length=512)
    input_group: str = Field(min_length=1,max_length=256)
    verified: Literal[True]


class Decision(Window):
    joint: str | None = Field(default=None,pattern=r"^[a-f0-9]{64}$")
    decision: Literal["approve", "correct", "reject"]
    target: str | None = None
    version: int | None = Field(default=None, ge=1)


class Draft(Operation):
    kind: Literal["fact", "lesson"]
    logical_key: str = Field(min_length=1, max_length=256)
    claim: str = Field(min_length=1, max_length=16000)
    conditions: dict[str, str | int | bool] = Field(default_factory=dict)
    source_ref: str = Field(min_length=1, max_length=512)
    input_group: str = Field(min_length=1, max_length=256)
    verified: Literal[True]
    legacy_id: int | None = Field(default=None, gt=0, le=2**63-1)


class Preference(Change):
    kind: Literal["preference"]
    logical_key: str = Field(min_length=1, max_length=256)
    claim: str = Field(min_length=1, max_length=16000)


class Feedback(Operation):
    run_id: str
    target_kind: Literal["run","request","read"]
    target_id: str
    kind: Literal["helpful","irrelevant","incorrect","missing","verified"]


def read():
    return Request(uuid4().hex, now_ms()+5000)


class ConsoleRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def invoke(request):
            try:
                response = await handle(request)
                response.headers["Cache-Control"] = "no-store"
                return response
            except (ConflictError, sqlite3.IntegrityError) as exc:
                raise HTTPException(409, "版本、操作 ID、来源或审核状态冲突，请刷新后核对") from exc
            except KeyError as exc:
                raise HTTPException(404, "记录不存在或已清理") from exc
            except Forbidden as exc:
                raise HTTPException(422, "内容含临时指令、禁存信息或敏感字段，未写入记忆") from exc
            except ValueError as exc:
                raise HTTPException(422, "请核对记忆内容与适用条件") from exc
            except TimeoutError as exc:
                raise HTTPException(504, "操作超时，请使用原操作 ID 重试") from exc
        return invoke


@contextmanager
def legacy(path, write=False):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=rw", uri=True)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if mode(db) != "legacy":
            raise HTTPException(409, "数据库状态已变化，请重启后端")
        yield db


def memory_router(manager):
    router = APIRouter(prefix="/api/memory", route_class=ConsoleRoute)
    project = manager.memory_project
    current = manager.memory_mode
    service = LongTerm(Store(manager.path), project) if current in ("p1", "recovery") else None

    def mm():
        if service is None:
            raise HTTPException(503, "当前数据库未启用 P1")
        return service

    @router.get("/status")
    def status():
        result = dict(mode=current, project=project, api_version=1)
        if service:
            with service.store.read(project, read()) as r:
                rows = r.items.db.execute("""SELECT legacy_id FROM legacy_map WHERE source_table='lessons'
                    AND status='quarantined' AND target_ref IS NULL ORDER BY legacy_id""")
                result["unassigned"] = [x[0] for x in rows]
                result["quarantined"] = dict(r.items.db.execute("""SELECT source_table,count(*)
                    FROM legacy_map WHERE status='quarantined' GROUP BY source_table"""))
            result["jobs"] = service.pending_deletions(read())
        return result

    @router.get("/items")
    def items(kind: str = "", state: str = "", source: str = "", q: str = "",
              limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
        with mm().store.read(project, read()) as r:
            return console.items(r, kind, state, source, q, limit, offset)

    @router.get("/items/{item}")
    def detail(item: str):
        with mm().store.read(project, read()) as r:
            return console.detail(r, item)

    @router.post("/items")
    def create(data: Draft | Preference):
        if isinstance(data, Preference):
            return {"item_id": mm().save_preference(data.write(), data.logical_key, data.claim, data.expected)}
        p = Proposal(data.kind, data.logical_key, data.claim, encode(data.conditions), ())
        return {"candidate_id": mm().propose_verified(data.write(), p, data.input_group,
                                                       data.source_ref, data.legacy_id)}

    @router.get("/candidates")
    def pending():
        with mm().store.read(project, read()) as r:
            return {"candidates": list(console.candidates(r))}

    @router.post("/candidates/{cid}/evidence")
    def supplement(cid: str, data: Supplement):
        return {"source_id":mm().supplement(data.write(),cid,data.expected,data.input_group,data.source_ref,stance=data.stance)}

    @router.post("/items/{item}/renew")
    def renew(item: str, data: Renewal):
        return {"revision_id":mm().renew(data.write(),item,data.expected,data.review_days,data.valid_days)}

    @router.post("/candidates/{cid}/decisions")
    def decide(cid: str, data: Decision):
        ref = mm().review(data.write(), cid, data.expected, data.decision,
                          target=data.target, version=data.version, joint=data.joint,
                          review_days=data.review_days,valid_days=data.valid_days)
        return {"result_ref": ref}

    @router.post("/items/{item}/revoke")
    def revoke(item: str, data: Change):
        return {"revision_id": mm().revoke(data.write(), item, data.expected)}

    @router.post("/items/{item}/recheck")
    def recheck(item: str, data: Change):
        return {"revision_id": mm().recheck(data.write(), item, data.expected)}

    @router.get("/items/{item}/impact")
    def impact(item: str):
        with mm().store.read(project, read()) as r:
            return console.impact(r, item)

    @router.delete("/items/{item}")
    def delete(item: str, data: Change):
        return {"job_id": mm().delete(data.write(), item, data.expected)}

    @router.get("/jobs/{job}")
    def job_status(job: str):
        return {"status": mm().job_status(read(), job)}

    @router.post("/jobs/{job}/cleanup")
    def cleanup(job: str, data: Operation):
        return {"job_id": mm().cleanup(data.write(), job), "status": "done"}

    @router.get("/feedback")
    def feedback_summary(offset: int = Query(0, ge=0), limit: int = Query(30, ge=1, le=100)):
        with mm().store.read(project, read()) as r:
            return feedback_service.summary(r, offset, limit)

    @router.post("/feedback")
    def feedback(data: Feedback):
        receipt = mm().store.write(project, data.write(), "owner_feedback", data.model_dump(),
                                   lambda r: feedback_service.record_owner(r, data))
        return {"feedback_id": receipt.result_ref}

    @router.get("/lessons")
    def lessons():
        if current == "recovery":
            return {"lessons": []}
        if current == "legacy":
            with legacy(manager.path) as db:
                rows = db.execute("""SELECT id,category,signal,action,pitfall,success,count,last_seen,
                    created_at FROM lessons ORDER BY last_seen DESC""")
                return {"lessons": [dict(row, success=bool(row["success"])) for row in rows]}
        with mm().store.read(project, read()) as r:
            return {"lessons": console.compatible(r.items.db, project)}

    @router.delete("/lessons/{lesson_id}")
    def delete_lesson(lesson_id: int = Path(ge=-(2**63), le=2**63-1)):
        if current == "recovery":
            raise HTTPException(503, "恢复期间请通过管理页删除")
        if current == "legacy":
            with legacy(manager.path, True) as db:
                return {"ok": db.execute("DELETE FROM lessons WHERE id=?", (lesson_id,)).rowcount == 1}
        with mm().store.read(project, read()) as r:
            db = r.items.db
            if db.execute("""SELECT count(*) FROM legacy_map WHERE source_table='lessons'
                    AND legacy_id=?""", (lesson_id,)).fetchone()[0] > 1:
                raise ConflictError("ambiguous ID")
            row = console.compatible(db, project, lesson_id)
            if not row:
                return {"ok": False}
        job = mm().delete(Operation(operation_id=uuid4().hex).write(), row["item_id"], row["lock_version"])
        mm().cleanup(Operation(operation_id=uuid4().hex).write(), job)
        return {"ok": True}

    return router

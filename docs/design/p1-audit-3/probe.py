"""P1 audit observations only. Synthetic reports, isolated SQLite, spawned local Reports."""
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from unittest.mock import patch

os.environ.update(ODELE_DB=":memory:",ODELE_MEMORY_MODE="auto",HF_HUB_OFFLINE="1",
                  DEEPSEEK_API_KEY="",CTF_API_KEY="")
from fastapi import FastAPI
from fastapi.testclient import TestClient
from backend.memory.api import memory_router
from backend.memory.test_api import op
from backend.controller import Controller
from backend.memory import calls
from backend.memory.build import build_id
from backend.memory.contracts import ConflictError
from backend.memory.inputs import capture_user
from backend.memory.lifecycle import write
from backend.memory.runtime import RunService
from backend.memory.session_tasks import Job
from backend.memory.test_session_tasks import SessionTasksTest
from scripts.memory_readiness import entries


@contextmanager
def fixture():
    case = SessionTasksTest()
    try:
        case.setUp()
        yield case
    finally:
        case.doCleanups()


def cross(team):
    with fixture() as c:
        plan = c.plan(team)
        # Unacknowledged batch publication, before run finalization.
        with patch.object(RunService,"finish",side_effect=TimeoutError("before close")):
            try:
                c.submit(plan)
            except TimeoutError:
                pass
        a = c.restart()
        def resume(session,plan,reset=()):
            p = c.manager.session_progress(session)
            return Controller(c.manager).run_memory_task(plan,session_id=session.id,action="resume",
                    expected=(p["run_id"],p["version"]),reset=reset)
        a = resume(a,plan)
        drafts = c.owner.pending(write())
        draft, = drafts
        item = c.owner.review(write(),draft.candidate_id,0,"approve")
        version = c.owner.get(write(),item)
        access = replace(plan.jobs[0].access,preferences=(),facts=("frequency",),conditions=(("template",2),))
        read = replace(plan,jobs=(Job("reader",(capture_user("demo","reader","query","Summarize cadence"),),access),*plan.jobs[1:]))
        with patch.object(RunService,"finish",side_effect=TimeoutError("before close")):
            try:
                c.submit(read)
            except TimeoutError:
                pass
        b = c.manager.active
        old = b.state["session_run"]
        sent = c.manager._db.execute("""SELECT revision_id FROM memory_reads
            WHERE run_id=? AND stage='sent'""",(old,)).fetchall()
        app = FastAPI()
        app.include_router(memory_router(c.manager))
        with TestClient(app,base_url="http://testserver/api/memory/") as client:
            data = client.get("feedback").json()
            call, = [x for x in data["calls"] if x["run_id"]==old and x["node_id"]=="reader"]
            record, = call["sent"]
            client.post("feedback",json=op(run_id=old,target_kind="read",target_id=record["read_id"],
                                           kind="helpful")).raise_for_status()
        b.state["writeup"] = "weekly"
        b.transcript.append({"type":"note","text":"weekly"})
        c.manager.save()
        c.owner.revoke(write(),item,version.lock_version)
        b = c.restart()
        status = c.manager.session_progress(b)["steps"]
        b = resume(b,read,("reader",))
        new = b.state["session_run"]
        with c.service.store.read("demo",write()) as r:
            all_calls = calls.report(r.items.db,"demo",0,30)["calls"]
        rated = [(x["request_id"],v["revision_id"]) for x in all_calls for v in x["sent"] if v["rating"]]
        result = dict(source_resume_calls=sum(x["run_id"]==a.state["session_run"] for x in all_calls),
                      pending_before_approval=len(drafts),
                      rating_stayed_on_original=rated==[(call["request_id"],version.head.revision_id)],
                      all_calls_statement_checked=all(x["statement_digest"] for x in all_calls),
                      prior_sent_expected=sent==[(version.head.revision_id,)],after_revoke=status,
                      resume_calls=len(c.ledger(new)),actual_input_has_old_value=b.task_answers["reader"]=="weekly",
                      resume_sent=c.manager._db.execute("""SELECT count(*) FROM memory_reads
                          WHERE run_id=? AND stage='sent'""",(new,)).fetchone()[0])
        p = c.manager.session_progress(b)
        again = Controller(c.manager).run_memory_task(read,session_id=b.id,action="retry",
                                                    expected=(new,p["version"]))
        result["retry_calls"] = len(c.ledger(again.state["session_run"]))
        result["retry_has_old_value"] = again.task_answers["reader"]=="weekly"
        # Reports returns 'weekly' iff this synthetic marker occurs in the actual final input.
        for name,text in (("exact","weekly"),("inline","Previous summary: weekly")):
            try:
                other = c.submit(replace(read,jobs=(Job("other",text,access),)))
                result[name] = "marker delivered" if other.task_answers["other"]=="weekly" else "clean"
            except ConflictError:
                result[name] = "rejected"
        return result


def lost_ack():
    with fixture() as c:
        finish = RunService.finish
        def lose(*args,**kwargs):
            finish(*args,**kwargs)
            raise TimeoutError("after close")
        with patch.object(RunService,"finish",lose):
            try:
                c.submit(c.plan())
            except TimeoutError:
                pass
        s = c.restart()
        return dict(session=s.state["status"],run=c.manager.session_progress(s)["status"],
                    pending_candidates=len(c.owner.pending(write())))


def incomplete():
    with fixture() as c:
        def totals():
            with c.service.store.read("demo",write()) as r:
                stats = calls.report(r.items.db,"demo",0,20)["call_totals"]
                return {k:stats[k] for k in ("total","pending","statement_matched","statement_tokens")}
        c.submit(c.plan())
        try:
            c.submit(c.plan(True,"exit"))
        except (EOFError,ConnectionError):
            pass
        before = totals()
        c.manager.delete(c.manager.active)
        return dict(before_delete=before,after_delete=totals())


if __name__=="__main__":
    result = dict(build=build_id(),locations=Counter(entries().values()),single=cross(False),
                  team=cross(True),lost_close_ack=lost_ack(),usage_scope=incomplete())
    print(json.dumps(result,indent=2,sort_keys=True))

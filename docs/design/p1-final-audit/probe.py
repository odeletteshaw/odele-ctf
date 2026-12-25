"""Offline observations only. Use a fresh fixture for every case. Never activate real transports."""
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
from unittest.mock import patch

os.environ.update(ODELE_DB=":memory:",ODELE_MEMORY_MODE="auto",HF_HUB_OFFLINE="1",
                  DEEPSEEK_API_KEY="",CTF_API_KEY="")
from backend.controller import Controller
from backend.manager import Manager, Session
from backend.memory.build import build_id, inventory
from backend.memory.contracts import ConflictError
from backend.memory.lifecycle import write
from backend.memory.test_billing import BillingTest
from backend.memory.test_multibatch import reports, job
from backend.memory.test_task_inputs import TaskInputTest, Recorder
from scripts.memory_readiness import entries
from scripts.memory_release import snapshot
from scripts.migrate_memory import recover, resume_p1


@contextmanager
def fixture(cls):
    f = cls()
    try:
        f.setUp()
        yield f
    finally:
        f.doCleanups()


def conflicting(reverse):
    with fixture(BillingTest) as f:
        base = reports(f.root,2)
        jobs = (job("weekly_report"),job("monthly_report",value="monthly"))
        f.submit(replace(base,jobs=jobs[::-1] if reverse else jobs))
        pending = f.owner.pending(write())
        chosen = next(c for c in pending if c.proposal.claim=="weekly")
        try:
            f.owner.review(write(),chosen.candidate_id,0,"approve")
        except ConflictError:
            return dict(candidates=len(pending),approval="blocked")
        answer = f.submit(replace(base,jobs=(job("cadence",value=None),))).task_answers["cadence"]
        return dict(candidates=len(pending),counter_refs=sum(len(c.proposal.counter_refs) for c in pending),
                    pending_after=len(f.owner.pending(write())),first_approved_recalled=answer=="weekly",
                    open_conflicts=f.manager._db.execute("SELECT count(*) FROM memory_conflicts WHERE state='open'").fetchone()[0])


def cross_session(team):
    with fixture(TaskInputTest) as f:
        base = f.plan(True)
        first,second = base.jobs
        jobs = (first,second) if team else (first,)
        downstream = replace(job("summary",value=None),depends_on=tuple(j.key for j in jobs),
                             input_from=("first",),access=first.access)
        plan = replace(base,jobs=jobs+(downstream,),provider=lambda run:Recorder(f.root/run,""))
        try:
            f.submit(replace(plan,before_send=lambda key,n:key!="summary"))
        except ConflictError:
            pass
        a = f.manager.active
        initial = f.manager.session_progress(a)
        b = f.submit(replace(base,jobs=(second,)))
        assert b.id!=a.id
        f.owner.revoke(write(),f.pref,1)
        f.restart()
        a = next(s for s in f.manager.sessions if s.id==a.id)
        cp = f.manager.session_progress(a)
        review = tuple(s["key"] for s in cp["steps"] if s["status"]=="review")
        n = len(f.prompts())
        Controller(f.manager).run_memory_task(plan,session_id=a.id,action="resume",
            expected=(cp["run_id"],cp["version"]),reset=review)
        sent = f.prompts()
        return dict(before=[s["status"] for s in initial["steps"]],review=review,
                    first_injected="bluepaper" in sent[0],new_sends=len(sent)-n,
                    revoked_in_new_sends=sum("bluepaper" in t for t in sent[n:]),
                    status=f.manager.session_progress(a)["status"])


def rollback():
    with fixture(BillingTest) as f:
        s,lines = f.interrupted(False)
        f.manager.delete(s)
        f.manager.close()
        image,ready = f.root/"recovery.db",f.root/"ready.db"
        route = recover(f.path,f.root/"absent.db",image)
        with manager_context(image) as manager, patch.object(Session,"start") as start:
            manager.new_session({},"synthetic","ordinary")
            count = start.call_count
        resume_p1(image,ready)
        f.path = ready
        f.manager = Manager(ready)
        before = f.report()["call_totals"]
        try:
            snapshot(ready)
            snapshot_allowed = True
        except ValueError:
            snapshot_allowed = False
        f.settle(lines)
        f.verify_cost(lines)
        return dict(route=route,ordinary_start_calls_stubbed=count,reopened=f.manager.memory_mode,
                    release_snapshot_allowed=snapshot_allowed,pending_at_reopen=before["pending"],erased=before["erased"],late_statement_matched=True)


@contextmanager
def manager_context(path):
    manager = Manager(path)
    try:
        yield manager
    finally:
        manager.close()


def overlap():
    with fixture(TaskInputTest) as f:
        seen = []
        def observe(key,n):
            with manager_context(f.path) as other:
                seen.append(other.session_progress(other.sessions[0])["status"])
            return False
        try:
            f.submit(f.plan(before=observe))
        except ConflictError:
            pass
        return dict(second_manager_observed=seen,dispatch_authorized=False)


def interactive():
    with fixture(TaskInputTest) as f:
        ctl = Controller(f.manager)
        plan = f.plan()
        s = ctl.run_memory_task(plan,request_id="initial")
        cp = f.manager.session_progress(s)
        expected = (cp["run_id"],cp["version"])
        f.restart()
        ctl = Controller(f.manager)
        observed = {}
        with patch.object(Session,"start") as worker:
            for method,args in (("guidance_session",(s.id,"continue")),("retry_session",(s.id,))):
                try:
                    observed[method] = getattr(ctl,method)(*args,expected=expected)
                except ConflictError as exc:
                    observed[method] = str(exc)
            observed["legacy_dispatches"] = worker.call_count
        replay = ctl.run_memory_task(plan,request_id="initial")
        observed["replay_same_run"] = replay.state["session_run"]==cp["run_id"]
        observed["replay_calls_total"] = len(f.ledger(cp["run_id"]))
        observed["replay_answers_available"] = bool(replay.task_answers)
        return observed


if __name__=="__main__":
    old = json.loads(Path("docs/design/memory-readiness-sample/frozen/manifest.json").read_text())
    result = dict(build=build_id(),file_count=len(inventory()),old_build=old["build"],
                  positions=entries(),counts=Counter(entries().values()),
                  conflict=[conflicting(reverse) for reverse in (False,True)],
                  cross_session={k:cross_session(k=="team") for k in ("single","team")},
                  interactive=interactive(),overlap=overlap(),rollback=rollback())
    print(json.dumps(result,indent=2,sort_keys=True))

"""Offline acceptance through Controller, spawned host/Worker and a separate mock bill."""
from contextlib import closing
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.controller import Controller
from backend.manager import Manager
from . import billing, test_billing, test_session_tasks as fixture
from .api import memory_router
from .context import Budget, byte_estimate
from .contracts import ConflictError, Query
from .inputs import capture_user
from .lifecycle import write
from .retrieval import Access
from .runtime import RunService
from .session_tasks import Job, Plan
from .test_api import op


@dataclass
class Transport:
    path: Path
    interrupt: bool
    count = staticmethod(byte_estimate)

    def send_metered(self,text,charge_id):
        key,*parts = text.splitlines()
        if key in ("cadence","control"):
            answer = next((x for x in ("weekly","monthly") if x in text),"empty")
        else:
            answer = json.loads(parts[0])["fields"]["frequency"]
            # Fail the task if a dependent report did not receive its exact inputs.
            if key.startswith("r"):
                expected = [{"source":k,"field":"frequency","value":"weekly"} for k in parents(int(key[1:]))]
                if [json.loads(x) for x in parts[1:]]!=expected:
                    raise ValueError("missing or unexpected upstream data")
        rid = uuid4().hex
        n,m = self.count(text),self.count(answer)
        bill = billing.Bill(charge_id,hashlib.sha256(rid.encode()).hexdigest(),n,m,2*n+5*m)
        with self.path.open("a") as out:
            print(json.dumps(asdict(bill)),file=out)
        with self.path.with_suffix(".sent").open("a") as out:
            print(json.dumps(text),file=out)
        if self.interrupt and key=="r09":
            os._exit(43)
        return dict(id=rid,model="mock",answer=answer,
                    usage=dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m))


def parents(i):
    start = (i-1)//4*4
    return tuple(f"r{k:02}" for k in range(start-3,start+1)) if start else ()


def job(key,depends=(),value="weekly"):
    access = Access("demo","host",Query("report","summary",()),Budget(4096,256,128,128))
    prompt = (capture_user("demo",key,"query",key),)
    if not value:
        return Job(key,prompt,replace(access,facts=("frequency",),conditions=(("template",2),)))
    report = json.dumps(dict(template=2,fields=dict(name=key,frequency=value)))
    return Job(key,prompt,access,capture_user("demo",key,"source",report),"frequency",depends,depends)


def reports(root,width,interrupt=False):
    jobs = tuple(job(f"r{i:02}",parents(i)) for i in range(1,13))
    def statement(run):
        return [(b.receipt,b.input_tokens,b.output_tokens,b.nano_usd)
                for b in reversed(test_billing.records(root/run))]
    return Plan(jobs,"mock",lambda run:Transport(root/run,interrupt),statement,batch_size=width)


def crash(path,width):
    with patch.object(Controller,"_cleanup_stale_envs"):
        manager = Manager(path)
        # Lose the host before in-process cleanup. Only startup may repair the run.
        with patch.object(RunService,"recover_orphans",side_effect=lambda *a:os._exit(44)):
            Controller(manager).run_memory_task(reports(path.parent,width,True))


class MultiBatchTest(unittest.TestCase):
    setUp = fixture.SessionTasksTest.setUp
    submit = fixture.SessionTasksTest.submit
    ledger = fixture.SessionTasksTest.ledger
    report = test_billing.BillingTest.report
    settle = test_billing.BillingTest.settle
    verify_cost = test_billing.BillingTest.verify_cost

    def sent(self,run):
        return [json.loads(line) for line in (self.root/run).with_suffix(".sent").read_text().splitlines()]

    def exercise(self,width):
        self.manager.close()
        with closing(mp.get_context("spawn").Process(target=crash,args=(self.path,width))) as proc:
            proc.start()
            proc.join(45)
            if proc.is_alive():
                proc.kill()
                proc.join()
            self.assertEqual(proc.exitcode,44)
        self.manager = Manager(self.path)
        session, = self.manager.sessions
        cp = self.manager.session_progress(session)
        parent = cp["run_id"]
        self.assertEqual(cp["status"],"interrupted")
        self.assertEqual([s["status"] for s in cp["steps"]],
                         ["confirmed"]*8+["review"]*width+["pending"]*(4-width))
        self.assertFalse(self.owner.pending(write()))
        plan = reports(self.root,width)
        keys = [j.key for j in plan.jobs]
        self.assertEqual([t.splitlines()[0] for t in self.sent(parent)],keys[:9])
        lines = test_billing.records(self.root/parent)
        self.assertEqual(len(lines),9)
        before = self.report()
        self.assertEqual(before["call_totals"]["pending"],1)
        self.assertEqual(len({c["wave_id"] for c in before["calls"] if c["confirmation_id"]}),8//width)
        self.assertEqual({c["node_id"] for c in before["calls"] if c["confirmation_id"]},set(keys[:8]))
        ctl = Controller(self.manager)
        args = dict(session_id=session.id,action="resume",expected=(parent,cp["version"]),reset=tuple(keys[8:8+width]))
        with self.assertRaises(ConflictError):
            ctl.run_memory_task(replace(plan,batch_size=2),**args)
        with self.assertRaises(ConflictError):
            ctl.run_memory_task(plan,**dict(args,reset=()))
        ctl.run_memory_task(plan,**args)
        current = self.manager.session_progress(session,history=True)
        child = current["run_id"]
        self.assertNotEqual(parent,child)
        self.assertEqual(current["status"],"completed")
        self.assertEqual(current["parent_version"],cp["version"])
        self.assertEqual([x["run_id"] for x in current["archives"]],[parent])
        self.assertEqual([s["status"] for s in current["steps"]],["confirmed"]*12)
        self.assertEqual([t.splitlines()[0] for t in self.sent(child)],keys[8:])
        self.assertEqual(session.task_answers,dict.fromkeys(keys[8:],"weekly"))
        lines.extend(test_billing.records(self.root/child))
        after = self.report()
        self.assertEqual(after["call_totals"]["total"],13)
        self.assertEqual(after["call_totals"]["pending"],1)
        self.assertIsNone(after["call_totals"]["statement_tokens"])
        self.assertEqual(len({c["wave_id"] for c in after["calls"] if c["run_id"]==child}),4//width)
        self.assertEqual(sorted(c["node_id"] for c in after["calls"] if c["confirmation_id"]),keys)
        self.settle([lines[8]])
        self.settle(lines[::-1])
        self.verify_cost(lines)
        draft, = self.owner.pending(write())
        self.assertEqual(len(set(draft.proposal.source_refs)),12)
        item = self.owner.review(write(),draft.candidate_id,0,"approve")

        def follow(expected):
            jobs = (job("cadence",value=None),)
            answers = {"cadence":expected}
            if width>1:
                control = job("control",value=None)
                jobs += (replace(control,access=replace(control.access,facts=())),)
                answers["control"] = "empty"
            s = self.submit(replace(plan,jobs=jobs))
            run = s.state["session_run"]
            lines.extend(test_billing.records(self.root/run))
            self.assertEqual(s.task_answers,answers)
            text,*others = self.sent(run)
            self.assertEqual(others,["control"] if width>1 else [])
            self.assertEqual([x for x in ("weekly","monthly") if x in text],
                             [] if expected=="empty" else [expected])
            calls = {c["node_id"]:c for c in self.report()["calls"] if c["run_id"]==run}
            call = calls["cadence"]
            if width>1:
                self.assertEqual(calls["control"]["sent"],[])
                self.assertEqual(calls["control"]["wave_id"],call["wave_id"])
                self.assertNotEqual(calls["control"]["attempt_id"],call["attempt_id"])
            self.assertEqual(call["selected"],[r["revision_id"] for r in call["sent"]])
            self.assertEqual(len(call["sent"]),int(expected!="empty"))
            return call

        original = follow("weekly")
        app = FastAPI()
        app.include_router(memory_router(self.manager))
        with TestClient(app,base_url="http://testserver/api/memory/") as client:
            result = client.post("feedback",json=op(run_id=child,target_kind="run",target_id=child,kind="verified"))
            self.assertEqual(result.status_code,200)
            for kind,key in (("read",original["sent"][0]["read_id"]),("request",original["request_id"])):
                result = client.post("feedback",json=op(run_id=original["run_id"],target_kind=kind,
                                                       target_id=key,kind="helpful"))
                self.assertEqual(result.status_code,200)
        revised = self.submit(replace(plan,jobs=(job("update",value="monthly"),)))
        lines.extend(test_billing.records(self.root/revised.state["session_run"]))
        draft, = self.owner.pending(write())
        self.assertIsNone(self.owner.get(write(),item).head)
        joint = self.owner.dispute(write(),draft.candidate_id)["snapshot"]
        self.owner.review(write(),draft.candidate_id,0,"correct",target=item,version=2,joint=joint)
        corrected = follow("monthly")
        self.assertNotEqual(original["selected"],corrected["selected"])
        self.owner.revoke(write(),item,3)
        follow("empty")
        rows = self.report()["calls"]
        self.assertEqual([c["request_id"] for c in rows if c["rating"]=="helpful"],[original["request_id"]])
        self.assertEqual([r["read_id"] for c in rows for r in c["sent"] if r["rating"]=="helpful"],
                         [original["sent"][0]["read_id"]])
        self.assertEqual([c["result_status"] for c in rows if c["sent"]],["review","review"])
        self.assertEqual([c["run_id"] for c in rows if c["run_rating"]=="verified"],[child]*4)
        self.assertEqual(len(lines),17 if width==1 else 20)
        self.assertEqual({b.charge_id for b in lines},{c["charge_id"] for c in rows})
        self.verify_cost(lines)
        bills = {r["charge_id"]:r for r in self.report()["billing"]}
        for line in lines:
            self.assertEqual(asdict(line),{k:bills[line.charge_id][k] for k in asdict(line)})
        # Remove the evidence before deleting the parent/child session.
        self.owner.cleanup(write(),self.owner.delete(write(),item,4))
        self.manager.delete(session)
        self.manager.close()
        self.manager = Manager(self.path)
        self.assertEqual(self.report()["call_totals"]["erased"],13)
        self.assertEqual(len(self.report()["calls"]),len(lines)-13)
        self.settle(lines)
        self.verify_cost(lines)

    def test_single(self):
        self.exercise(1)

    def test_team(self):
        self.exercise(4)

    def test_invalid_dependency(self):
        plan = reports(self.root,4)
        for keys in (("r01","r01"),("r02",),("r03",),("unknown",)):
            with self.subTest(keys=keys), self.assertRaises(ValueError):
                replace(plan,jobs=(job("r01"),job("r02",keys),job("r03"))).steps("demo")

    def test_missing_previous_bill_blocks_only_current_wave(self):
        plan = reports(self.root,4)
        with self.assertRaises(ConflictError):
            self.submit(replace(plan,statement=lambda run:plan.statement(run)[:4]))
        rows = self.report()["calls"]
        self.assertEqual(len(rows),8)
        self.assertEqual(sorted(c["node_id"] for c in rows if c["confirmation_id"]),["r01","r02","r03","r04"])
        self.assertFalse(self.owner.pending(write()))

    def test_revoke_between_batches(self):
        plan = fixture.SessionTasksTest.plan(self,True)
        first,second = plan.jobs
        second = replace(second,access=first.access,depends_on=("first",),input_from=("first",))
        seen = []
        def revoke(key,n):
            seen.append(key)
            if key=="second":
                self.owner.revoke(write(),self.pref,1)
        with self.assertRaises(ConflictError):
            self.submit(replace(plan,jobs=(first,second),before_send=revoke))
        self.assertEqual(seen,["first","second"])
        self.assertEqual([c["node_id"] for c in self.report()["calls"]],["first"])
        self.assertFalse(self.owner.pending(write()))
        steps = self.manager.session_progress(self.manager.active)["steps"]
        self.assertEqual([s["status"] for s in steps],["review","review"])

    def test_ready_order_and_barrier_only(self):
        plan = reports(self.root,2)
        jobs = (job("a"),replace(job("b"),depends_on=("a",)),job("c"),
                replace(job("d"),depends_on=("b","c")))
        s = self.submit(replace(plan,jobs=jobs))
        self.assertEqual(s.task_answers,dict.fromkeys("abcd","weekly"))
        self.assertEqual([t.splitlines()[0] for t in self.sent(s.state["session_run"])],list("acbd"))
        self.assertEqual(len({c["wave_id"] for c in self.report()["calls"]}),3)

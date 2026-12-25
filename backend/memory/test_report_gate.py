"""AF-3. Real HTTP handlers, isolated data, disposable mock roles and spawned Workers."""
import json
import os
import time
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.controller import Controller
from scripts.memory_acceptance_drill import drill_policy, synthetic_plan
from scripts.memory_bundle import Excluded, enroll, lock, sha
from scripts.memory_report_demo import SimulatedRoles, interactive
from scripts.memory_sampling import Ledger, initialize, scope
from . import test_session_tasks
from .api import memory_router
from .report_console import report_router
from .report_gate import ReportGate, Sample
from .repositories.base import encode
from .test_api import op
from .test_report_console import URL, MEM, source


class GateTest(unittest.TestCase):
    def setUp(self):
        test_session_tasks.SessionTasksTest.setUp(self)
        self.enterContext(patch.dict(os.environ,ODELE_REPORT_TASKS="governed"))

    def web(self,gate):
        app = FastAPI()
        app.include_router(report_router(Controller(self.manager),gate))
        app.include_router(memory_router(self.manager))
        return self.enterContext(TestClient(app))

    def test_interactive(self):
        g = interactive(self.root,"demo")
        c = self.web(g)
        for team in (False,True):
            req = op(source=source(team,True,2))
            self.assertEqual(c.post(URL+"/control/pause?paused=true").status_code,200)
            self.assertEqual(c.post(URL,json=req).status_code,409)
            self.assertEqual(c.post(URL+"/control/pause?paused=false").status_code,200)
            res = c.post(URL,json=req)
            self.assertEqual(res.status_code,200,res.text)
            self.assertEqual(c.post(URL,json=req).json(),res.json())
            detail = c.get(URL+"/"+str(res.json()["id"])).json()
            self.assertEqual(len(detail["calls"]),2)
        status = g.status()
        self.assertEqual((status["calls"],status["matched"],status["pending"]),(4,4,0))
        row = self.manager._db.execute("SELECT sum(nano_usd),sum(input_tokens+output_tokens) FROM memory_billing").fetchone()
        self.assertEqual(tuple(row),(status["nano"],status["tokens"]))
        g.ledger.revoke()
        self.assertEqual(c.post(URL,json=op(source=source(True,True))).status_code,422)
        self.assertEqual(g.status()["calls"],4)

    def test_limits_and_build(self):
        g = interactive(self.root,"demo",max_nano=1)
        c = self.web(g)
        req = op(source=source(False,False,1))
        with patch("backend.memory.report_gate.build_id",return_value="0"*64):
            self.assertEqual(c.post(URL,json=req).status_code,422)
        self.assertFalse(self.manager.sessions)
        self.assertEqual(c.post(URL,json=req).status_code,422)
        self.assertEqual(g.status()["calls"],0)
        self.assertFalse(list((g.ledger.vault/"provider").iterdir()))

    def test_bad_statement(self):
        g = interactive(self.root,"demo")
        c = self.web(g)
        from .report_gate import reconcile_statement
        def mismatch(calls,statement,p):
            row = json.loads(statement)
            row["nano"] += 1
            return reconcile_statement(calls,encode(row).encode(),p)
        with patch("backend.memory.report_gate.reconcile_statement",mismatch):
            self.assertEqual(c.post(URL,json=op(source=source(True,True,4))).status_code,422)
        self.assertEqual(c.post(URL,json=op(source=source(False,True,1))).status_code,409)
        self.assertEqual((g.status()["calls"],g.status()["pending"],g.status()["matched"]),(1,1,0))
        self.assertFalse(c.get(MEM+"candidates").json()["candidates"])
        self.assertTrue(Ledger(g.ledger.vault,g.ledger.binding).status()["pending"])

    def test_stop_in_wave(self):
        g = interactive(self.root,"demo")
        c = self.web(g)
        original = g.ledger.dispatch
        def stop(*args):
            response = original(*args)
            window = dict(release=g.ticket["release"],project="demo",sequence=1,observed=int(time.time()),
                          pairs=100,baseline_tokens=100,candidate_tokens=100,regressions=0,errors=0,
                          boundary_events=1,invalid_memory=0,inconsistent=False)
            with self.assertRaises(ValueError):
                g.check("demo",window)
            return response
        with patch.object(g.ledger,"dispatch",stop):
            self.assertEqual(c.post(URL,json=op(source=source(True,True,4))).status_code,422)
        self.assertEqual(g.status()["stopped"],"unsafe_memory")
        self.assertEqual(g.status()["calls"],1)
        self.assertFalse(c.get(MEM+"candidates").json()["candidates"])
        bill = self.manager._db.execute("SELECT nano_usd FROM memory_billing").fetchone()
        self.assertEqual(bill[0],g.status()["nano"])
        g.pause(False)
        self.assertEqual(c.post(URL,json=op(source=source(False,True,1))).status_code,422)
        self.assertEqual(g.status()["calls"],1)

    def test_registered(self):
        # Seed an approved fact outside the sample, using a separate interactive budget.
        c = self.web(interactive(self.root,"demo"))
        self.assertEqual(c.post(URL,json=op(source=source(False,True,1))).status_code,200)
        draft, = c.get(MEM+"candidates").json()["candidates"]
        item = c.post(MEM+"candidates/"+draft["candidate_id"]+"/decisions",json=op(expected=0,decision="approve")).json()["result_ref"]
        revision = c.get(MEM+"items/"+item).json()["revisions"][0]["revision_id"]
        plan = synthetic_plan()
        plan.experiment = "report-http-drill"
        plan.timeout_ms,plan.token_limit = 30000,4096
        tasks = {}
        for i,team in ((0,True),(1,False)):
            case = plan.cases[i]
            task = source(team,True,2 if team else 1,None)
            tasks[case.case] = task
            case.input_hash = sha(encode(task).encode())
            case.scenario = "relevant"
            case.labels = [case.labels[0].model_copy(update=dict(query="report-"+str(x["number"]),
                            relevant=[revision])) for x in task["reports"]]
        folder,registry,vault = (self.root/x for x in ("plan","registry","vault"))
        excluded = Excluded(group="dev",input_hash=sha(b"dev")).model_dump_json().encode()
        pin = enroll(folder,excluded,lock(plan,excluded,folder,mode="drill"),registry)
        policy = drill_policy().model_copy(update={"min_pairs":2})
        args = folder,registry,pin,policy,vault
        roles = SimulatedRoles()
        permit = roles.permit(scope(*args),vault)
        ledger = Ledger(vault,initialize(*args,permit=permit))
        def score(case,answers):
            return all(v=="weekly" for v in answers.values())
        clock = self.enterContext(patch("time.time",return_value=time.time()))
        for case,task in tasks.items():
            for arm in "ABC":
                gate = roles.gate(ledger,"demo",Sample(folder,registry,case,0,arm,score))
                client = self.web(gate)
                self.assertEqual(client.post(URL,json=op(source=task|dict(memory=False))).status_code,422)
                response = client.post(URL,json=op(source=task))
                self.assertEqual(response.status_code,200,response.text)
                trial = response.json()["trial"]
                self.assertEqual(trial["passed"],arm!="A")
                self.assertEqual(trial["boundary_events"],0)
                self.assertEqual(trial["calls"],len(task["reports"]))
                for trace in trial["traces"]:
                    self.assertEqual(trace["sent"],[] if arm=="A" else [revision])
                self.assertEqual(client.post(URL,json=op(source=task)).status_code,422)
        self.assertEqual(ledger.status()["calls"],9)
        self.assertEqual(gate.status()["matched"],9)
        ledger.export(self.root/"events")
        self.assertEqual(len((self.root/"events").read_text().splitlines()),6)
        # The two real paired observations exceed 15% on these very short prompts.
        with patch("time.time",return_value=time.time()+2):
            self.assertEqual(client.post(URL,json=op(source=task)).status_code,422)
        self.assertEqual(gate.status()["stopped"],"cost")
        self.assertEqual(ledger.status()["calls"],9)

    def test_authority_must_match(self):
        g = interactive(self.root,"demo")
        with self.assertRaises(ValueError):
            ReportGate(g.ledger,g.ticket,SimulatedRoles().trust,g.votes)
        with self.assertRaises(ValueError):
            ReportGate(g.ledger,g.ticket|dict(mode="formal"),g.trust,g.votes)
        g.votes = g.votes[:1]
        c = self.web(g)
        self.assertEqual(c.post(URL,json=op(source=source(False,True,1))).status_code,422)
        self.assertEqual(g.status()["stopped"],"approval")
        self.assertEqual(g.status()["calls"],0)

    def test_team_call_limit_and_reopen(self):
        g = interactive(self.root,"demo",max_calls=1)
        c = self.web(g)
        self.assertEqual(c.post(URL,json=op(source=source(True,True,3))).status_code,422)
        self.assertEqual(g.status()["matched"],1)
        self.assertFalse(c.get(MEM+"candidates").json()["candidates"])
        other = ReportGate(Ledger(g.ledger.vault,g.ledger.binding),g.ticket,g.trust,g.votes)
        self.assertEqual(self.web(other).post(URL,json=op(source=source(False,True,1))).status_code,422)
        self.assertEqual(other.status()["calls"],1)

    def test_interactive_token_cap(self):
        g = interactive(self.root,"demo",max_tokens=1)
        c = self.web(g)
        self.assertEqual(c.post(URL,json=op(source=source(False,True,1))).status_code,422)
        self.assertEqual(g.status()["calls"],0)

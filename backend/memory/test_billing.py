"""Disposable hosts, real local Worker IPC, synthetic USD charges only."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
import hashlib
import json
import multiprocessing as mp
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

from backend.controller import Controller
from backend.manager import Manager
from . import billing, calls, test_session_tasks as fixture
from .context import byte_estimate
from .contracts import ConflictError
from .lifecycle import write
from .transaction import Store


@dataclass
class Provider:
    path: Path
    fault: str
    count = staticmethod(byte_estimate)

    def send_metered(self,text,charge_id):
        answer = "weekly" if "weekly" in text else "empty"
        n,m = self.count(text),self.count(answer)
        rid = "same-provider-id" if self.fault=="reuse" else uuid4().hex
        line = billing.Bill(charge_id,hashlib.sha256(rid.encode()).hexdigest(),n,m,2*n+5*m)
        with self.path.open("a") as out:
            print(json.dumps(asdict(line)),file=out)
        if self.fault=="exit" or (self.fault=="last" and answer=="empty"):
            os._exit(43)
        return dict(id=rid,model="mock",answer=answer,
                    usage=dict(prompt_tokens=n,completion_tokens=m,total_tokens=n+m))


def records(path):
    return [billing.Bill(**json.loads(line)) for line in path.read_text().splitlines()]


def priced(root,team=False,fault=""):
    plan = fixture.SessionTasksTest().plan(team)
    def statement(run):
        if fault=="host":
            os._exit(44)
        return [(b.receipt,b.input_tokens,b.output_tokens,b.nano_usd)
                for b in reversed(records(root/run))]
    return replace(plan,provider=lambda run:Provider(root/run,fault),statement=statement)


def crash(path):
    with patch.object(Controller,"_cleanup_stale_envs"):
        Controller(Manager(path)).run_memory_task(priced(path.parent,True,"host"))


class BillingTest(unittest.TestCase):
    setUp = fixture.SessionTasksTest.setUp
    submit = fixture.SessionTasksTest.submit
    ledger = fixture.SessionTasksTest.ledger

    def restart(self):
        self.manager.close()
        self.manager = Manager(self.path)

    def report(self,project="demo",limit=30):
        with Store(self.path).read(project,write()) as r:
            return calls.report(r.items.db,project,0,limit)

    def settle(self,lines,req=None,project="demo"):
        return billing.reconcile(Store(self.path),project,req or write(),lines)

    def interrupted(self,team):
        with self.assertRaises((EOFError,ConnectionError)):
            self.submit(priced(self.root,team,"last" if team else "exit"))
        s = self.manager.active
        lines = records(self.root/s.state["session_run"])
        self.assertEqual(len(lines),1+int(team))
        return s,lines

    def verify_cost(self,lines):
        stats = self.report()["call_totals"]
        self.assertEqual(stats["total"],len(lines))
        self.assertEqual(stats["statement_tokens"],sum(b.input_tokens+b.output_tokens for b in lines))
        self.assertEqual(stats["cost_nano_usd"],sum(b.nano_usd for b in lines))
        self.assertEqual((stats["pending"],stats["unsettled"]),(0,0))

    def exercise(self,team):
        s,lines = self.interrupted(team)
        rid = s.state["session_run"]
        before = self.report()["call_totals"]
        self.manager.delete(s)
        self.restart()
        result = self.report()
        after = result["call_totals"]
        self.assertEqual(after,dict(before,retained=0,erased=len(lines)))
        self.assertEqual(after["pending"],1)
        self.assertIsNone(after["statement_tokens"])
        self.assertIsNone(after["cost_nano_usd"])
        self.assertFalse(result["calls"])
        self.assertEqual(self.report("other")["billing"],[])
        for value in (rid,"bluepaper","weekly","Extract frequency","attempt_id","run_id","request_id"):
            self.assertNotIn(value,json.dumps(result))
        with self.assertRaises(ConflictError):
            self.settle([*lines[:-1],replace(lines[-1],input_tokens=lines[-1].input_tokens+1)])
        self.assertEqual(after,self.report()["call_totals"])
        with self.assertRaises(ConflictError):
            self.settle([lines[0],lines[0]])
        with self.assertRaises(ConflictError):
            self.settle([replace(lines[0],charge_id="f"*64)])
        req = write()
        with ThreadPoolExecutor(2) as pool:
            replies = list(pool.map(lambda rows:self.settle(rows,req),(lines,lines[::-1])))
        self.assertEqual(*replies)
        self.settle(lines)
        with self.assertRaises(ConflictError):
            self.settle([replace(lines[0],nano_usd=111111)])
        self.restart()
        self.verify_cost(lines)
        self.assertEqual(len(records(self.root/rid)),len(lines))
        self.assertFalse(self.manager.sessions)
        self.assertFalse(self.owner.pending(write()))

    def test_single_late_statement(self):
        self.exercise(False)

    def test_team_late_statement(self):
        self.exercise(True)

    def test_partial_price_and_project_isolation(self):
        s,lines = self.interrupted(True)
        self.manager.delete(s)
        store = Store(self.path)
        store.write("other",write(),"init",{},lambda r:None,create_scope="project")
        with self.assertRaises(ConflictError):
            self.settle(lines,project="other")
        self.settle(lines[:1])
        self.restart()
        t = self.report()["call_totals"]
        self.assertEqual((t["priced"],t["known_nano_usd"],t["pending"]),(1,lines[0].nano_usd,1))
        self.assertIsNone(t["cost_nano_usd"])
        self.assertIsNone(t["statement_tokens"])
        self.settle([replace(lines[1],nano_usd=None)])
        t = self.report()["call_totals"]
        self.assertEqual(t["unsettled"],0)
        self.assertIsNone(t["cost_nano_usd"])
        self.assertEqual(t["statement_tokens"],sum(b.input_tokens+b.output_tokens for b in lines))
        self.settle(lines)
        self.verify_cost(lines)
        self.assertEqual(self.report("other")["call_totals"]["total"],0)

    def test_process_restart_before_statement(self):
        self.manager.close()
        proc = mp.get_context("spawn").Process(target=crash,args=(self.path,))
        proc.start()
        try:
            proc.join(30)
            self.assertEqual(proc.exitcode,44)
        finally:
            if proc.is_alive():
                proc.kill()
                proc.join()
            proc.close()
        self.manager = Manager(self.path)
        s, = self.manager.sessions
        self.assertEqual(s.state["status"],"interrupted")
        lines = records(self.root/s.state["session_run"])
        self.assertEqual(self.report()["call_totals"]["unsettled"],2)
        self.manager.delete(s)
        self.restart()
        self.assertEqual(self.report()["call_totals"]["unsettled"],2)
        self.settle(lines)
        self.verify_cost(lines)

    def test_reused_receipt_after_delete(self):
        s = self.submit(priced(self.root,fault="reuse"))
        lines = records(self.root/s.state["session_run"])
        self.manager.delete(s)
        self.restart()
        self.verify_cost(lines)
        with self.assertRaises(ConflictError):
            self.submit(priced(self.root,fault="reuse"))
        totals = self.report()["call_totals"]
        self.assertEqual((totals["total"],totals["conflicts"],totals["priced"]),(2,1,1))
        self.assertEqual(totals["known_nano_usd"],lines[0].nano_usd)
        self.assertIsNone(totals["cost_nano_usd"])
        with self.assertRaises(ConflictError):
            self.settle(records(self.root/self.manager.active.state["session_run"]))

    def test_paid_before_publication_failure(self):
        with patch.object(calls,"bind_result",side_effect=RuntimeError("publish")):
            with self.assertRaisesRegex(RuntimeError,"publish"):
                self.submit(priced(self.root,True))
        s = self.manager.active
        lines = records(self.root/s.state["session_run"])
        self.assertFalse(self.owner.pending(write()))
        self.verify_cost(lines)
        self.assertTrue(all(x["result_status"]=="unconfirmed" for x in self.report()["calls"]))
        self.manager.delete(s)
        self.verify_cost(lines)
        self.assertEqual(len(self.report(limit=1)["billing"]),1)

    def test_legacy_upgrade_and_delete_rollback(self):
        s = self.submit(fixture.SessionTasksTest.plan(self,True))
        db = self.manager._db
        before = self.report()["call_totals"]
        self.assertIsNone(before["cost_nano_usd"])
        with db:
            db.execute("DROP TABLE memory_billing")
            db.execute("""CREATE TRIGGER block BEFORE DELETE ON sessions
                BEGIN SELECT RAISE(ABORT,'injected'); END""")
        self.assertEqual(self.report()["call_totals"],before)
        with self.assertRaises(ConflictError):
            self.manager.delete(s)
        self.assertEqual(self.report()["call_totals"],before)
        with db:
            db.execute("DROP TRIGGER block")
        self.manager.delete(s)
        self.restart()
        self.assertEqual(self.report()["call_totals"],dict(before,retained=0,erased=2))

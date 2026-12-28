"""Public report endpoints, disposable app process, local mock transport only."""
from contextlib import closing
from dataclasses import replace
import json
import multiprocessing as mp
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.controller import Controller
from backend.manager import Manager
from . import report_console as console, test_session_tasks
from .api import memory_router
from .runtime import RunService
from .test_api import op

URL = "/api/report-tasks"
MEM = "/api/memory/"


def source(team,memory,n=12,frequency="weekly"):
    return dict(team=team,memory=memory,reports=[
        dict(number=i,frequency=frequency if i%2 or memory else None) for i in range(1,n+1)])


class Recording(console.LocalReport):
    def send(self,text):
        with Path(os.environ["ODELE_DB"]).with_suffix(".sent").open("a") as out:
            print(json.dumps(text),file=out)
        return super().send(text)


def crash(team,memory):
    from backend.app import app
    build = console.make_plan
    def interrupted(*args):
        return replace(build(*args),before_send=lambda key,n:key!="report-9")
    # Worker is stopped by the host first. Lose the host before it can reconcile.
    with patch.object(console,"make_plan",interrupted),patch.object(console,"LocalReport",Recording), \
         patch.object(RunService,"recover_orphans",side_effect=lambda *a:os._exit(43)):
        with TestClient(app) as client:  # `with` runs the lifespan (registers routers)
            client.post(URL,json=op(source=source(team,memory)))


class ReportTest(unittest.TestCase):
    def setUp(self):
        test_session_tasks.SessionTasksTest.setUp(self)
        self.enterContext(patch.dict(os.environ,ODELE_REPORT_TASKS="mock"))
        self.enterContext(patch.object(console,"LocalReport",Recording))
        self.open()

    def open(self):
        app = FastAPI()
        app.include_router(console.report_router(Controller(self.manager)))
        app.include_router(memory_router(self.manager))
        self.c = self.enterContext(TestClient(app))

    def post(self,url,**body):
        response = self.c.post(url,json=op(**body))
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def get(self,url):
        response = self.c.get(url)
        self.assertEqual(response.status_code,200,response.text)
        return response.json()

    def sent(self):
        return [json.loads(x) for x in self.path.with_suffix(".sent").read_text().splitlines()]

    def exercise(self,team,memory):
        if not memory:
            self.post(URL,source=source(False,True,1))
            draft, = self.get(MEM+"candidates")["candidates"]
            self.post(MEM+"candidates/"+draft["candidate_id"]+"/decisions",expected=0,decision="approve")
        start = len(self.sent()) if not memory else 0
        self.manager.close()
        with closing(mp.get_context("spawn").Process(target=crash,args=(team,memory))) as p:
            p.start()
            p.join(45)
            if p.is_alive():
                p.kill()
                p.join()
            self.assertEqual(p.exitcode,43)
        self.manager = Manager(self.path)
        self.open()
        index = self.get(URL)["tasks"][0]
        self.assertEqual(index["status"],"interrupted")
        url = f"{URL}/{index['id']}"
        info = self.get(url)
        cp = info["progress"]
        self.assertEqual([x["status"] for x in cp["steps"][:8]],["confirmed"]*8)
        self.assertEqual(info["source"],source(team,memory))
        self.assertFalse(self.get(MEM+"candidates")["candidates"])
        reset = [x["key"] for x in cp["steps"] if x["status"]=="review"]
        self.assertEqual(len(reset),4 if team else 1)
        args = dict(run_id=cp["run_id"],version=cp["version"],action="resume",reset=reset)
        for delta in (dict(reset=[]),dict(version=1),dict(memory=not memory)):
            self.assertEqual(self.c.post(url,json=op(**(args|delta))).status_code,409)
        req = op(**args)
        result = self.c.post(url,json=req)
        self.assertEqual(result.status_code,200,result.text)
        self.assertEqual(self.c.post(url,json=req).json(),result.json())
        done = self.get(url)
        self.assertEqual([x["status"] for x in done["progress"]["steps"]],["confirmed"]*12)
        self.assertEqual(len(done["calls"]),12)
        self.assertEqual(sum(c["inherited"] for c in done["calls"]),8)
        self.assertEqual(len(self.sent())-start,12)
        self.assertEqual(len(self.get(MEM+"candidates")["candidates"]),int(memory))
        self.assertFalse(any(c["reads"] for c in done["calls"]))
        self.assertFalse(any("Memory " in t for t in self.sent()[start:]))
        retry = self.post(url,action="retry",run_id=done["run_id"],version=done["progress"]["version"],memory=False)
        self.assertNotEqual(retry["run_id"],done["run_id"])
        latest = self.get(url)
        self.assertEqual(len(latest["history"]),3)
        self.assertFalse(latest["source"]["memory"])
        self.assertEqual(sum(c["inherited"] for c in latest["calls"]),0)
        self.assertEqual(len(self.sent())-start,24)
        self.assertEqual(len(self.get(MEM+"candidates")["candidates"]),int(memory))
        self.assertFalse(self.manager._db.execute("PRAGMA foreign_key_check").fetchall())
        if memory:
            self.recall(team)

    def recall(self,team):
        draft, = self.get(MEM+"candidates")["candidates"]
        self.assertEqual(draft["independent_groups"],12)
        item = self.post(MEM+"candidates/"+draft["candidate_id"]+"/decisions",expected=0,decision="approve")["result_ref"]
        payload = source(team,True,2 if team else 1,None)
        sid = self.post(URL,source=payload)["id"]
        url = f"{URL}/{sid}"
        data = self.get(url)
        self.assertIn("weekly",self.sent()[-1])
        call = data["calls"][0]
        read, = call["reads"]
        self.assertEqual(read["item_id"],item)
        self.assertEqual(read["frequency"],"weekly")
        detail = self.get(MEM+"items/"+item)
        self.assertEqual(len(detail["revisions"][0]["evidence"]),12)
        for kind,key,rating in (("run",call["run_id"],"verified"),("request",call["request_id"],"helpful"),
                                ("read",read["read_id"],"helpful")):
            self.post(MEM+"feedback",run_id=call["run_id"],target_kind=kind,target_id=key,kind=rating)
        rows = [x for x in self.get(MEM+"feedback?limit=100")["calls"] if x["run_id"]==call["run_id"]]
        self.assertEqual([x["request_id"] for x in rows if x["rating"]],[call["request_id"]])
        self.assertEqual([r["read_id"] for x in rows for r in x["sent"] if r["rating"]],[read["read_id"]])
        self.assertTrue(all(x["run_rating"]=="verified" for x in rows))
        self.post(MEM+"items/"+item+"/revoke",expected=read["lock_version"])
        stale = self.get(url)
        self.assertNotIn("weekly",str(stale))
        self.assertFalse(stale["calls"][0]["valid"])
        self.post(url,action="retry",run_id=data["run_id"],version=data["progress"]["version"])
        self.assertNotIn("weekly",self.sent()[-1])
        self.assertFalse(self.get(url)["calls"][0]["reads"])

    def test_single(self):
        self.exercise(False,True)

    def test_team(self):
        self.exercise(True,True)

    def test_single_off(self):
        self.exercise(False,False)

    def test_team_off(self):
        self.exercise(True,False)

    def test_denied_and_replay(self):
        req = op(source=source(False,False,1))
        for extra in (dict(project="foreign"),dict(provider="external"),dict(prompt="arbitrary"),dict(access={})):
            self.assertEqual(self.c.post(URL,json=req|extra).status_code,422)
        with patch.dict(os.environ,ODELE_REPORT_TASKS="off"):
            self.assertEqual(self.c.post(URL,json=req).status_code,503)
        row = self.c.post(URL,json=req).json()
        self.assertEqual(self.c.post(URL,json=req).json(),row)
        self.assertEqual(len(self.sent()),1)
        self.assertEqual(self.c.post(URL,json=req|dict(source=source(True,False,1))).status_code,409)
        other = self.post(URL,source=source(True,False,1))
        url = f"{URL}/{row['id']}"
        self.assertEqual(self.c.post(url,json=op(action="retry",run_id=other["run_id"],version=1)).status_code,404)
        self.manager.delete(self.manager.sessions[0])
        self.assertEqual(self.c.get(url).status_code,404)
        self.assertEqual(self.c.post(URL,json=req).status_code,409)
        self.assertEqual(self.manager._db.execute("SELECT count(*) FROM memory_report_inputs").fetchone()[0],1)

    def test_changed_input_blocks_restore(self):
        task = self.post(URL,source=source(False,False,1))
        url = f"{URL}/{task['id']}"
        version = self.get(url)["progress"]["version"]
        with self.manager._db as db:
            db.execute("UPDATE memory_report_inputs SET source_json=? WHERE run_id=?",
                       (json.dumps(source(False,True,1)),task["run_id"]))
        self.assertEqual(self.c.get(url).status_code,409)
        for action in ("resume","retry"):
            req = op(action=action,run_id=task["run_id"],version=version)
            self.assertEqual(self.c.post(url,json=req).status_code,409)
        self.assertEqual(len(self.sent()),1)

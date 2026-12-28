import os
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.db import SCHEMA
from scripts.migrate_memory import migrate
from .api import memory_router
from .switch import mode


def op(**data):
    return dict(operation_id=uuid4().hex, **data)


def draft(claim="新内容", **args):
    return op(kind="lesson", logical_key="示例", claim=claim, source_ref="private-"+claim,
              input_group="private-group", verified=True, **args)


class ConsoleTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)/"console.db"
        self.enterContext(patch.dict(os.environ, ODELE_MEMORY_MODE="auto"))
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA + """
                INSERT INTO lessons(id,signal,action) VALUES(7,'old-only','raw'),(9,'other','raw');
                INSERT INTO memories(id,content) VALUES(1,'old-only');""")
            migrate(db)
        self.client = self.open()

    def open(self, project="local"):
        app = FastAPI()
        with closing(sqlite3.connect(self.path)) as db:
            manager = SimpleNamespace(path=self.path, memory_project=project, memory_mode=mode(db))
        app.include_router(memory_router(manager))
        client = TestClient(app, base_url="http://testserver/api/memory/")
        self.addCleanup(client.close)
        return client

    def publish(self):
        cid = self.client.post("items", json=draft(legacy_id=7)).json()["candidate_id"]
        return self.client.post(f"candidates/{cid}/decisions",
                                json=op(decision="approve", expected=0)).json()["result_ref"]

    def test_review_history_and_replay(self):
        c = self.client
        self.assertEqual(c.get("lessons").json(), {"lessons":[]})
        self.assertEqual(c.get("status").json()["unassigned"], [7,9])
        item = self.publish()
        url = f"items/{item}"
        data = draft("修正")
        cid = c.post("items", json=data).json()["candidate_id"]
        self.assertEqual(c.post("items", json=data).json()["candidate_id"], cid)
        self.assertEqual(c.post("items", json=dict(data, claim="变更")).status_code, 409)
        candidate = c.get("candidates").json()["candidates"][0]
        self.assertEqual(candidate["target"]["body"], "新内容")
        decision = f"candidates/{cid}/decisions"
        self.assertEqual(c.post(decision,json=op(decision="approve", expected=0)).status_code,409)
        self.assertEqual(candidate["target"]["state"],"suspended")
        change = op(decision="correct",expected=0,target=item,version=2,joint=candidate["dispute"]["snapshot"])
        self.assertEqual(c.post(decision,json=change).json(), {"result_ref":item})
        self.assertEqual(c.post(decision,json=change).json(), {"result_ref":item})
        self.assertEqual(c.post(url+"/revoke",json=op(expected=1)).status_code,409)
        detail = c.get(url)
        self.assertEqual(detail.headers["Cache-Control"], "no-store")
        self.assertNotIn("private-", detail.text)
        history = detail.json()["revisions"]
        self.assertEqual([v["body"] for v in history], ["修正","新内容"])
        for version in history:
            evidence = version["evidence"][0]
            self.assertEqual(evidence["verification"],"verified")
            self.assertEqual(len(evidence["source_digest"]),64)
        self.assertEqual(c.get("items",params={"q":"修正","source":evidence["source_object_id"]}).json()["total"],0)
        self.assertEqual(c.get("lessons").json()["lessons"][0]["action"],"修正")
        self.assertEqual(c.post(url+"/revoke",json=op(expected=3)).status_code,200)
        self.assertNotIn("修正",c.get(url).text)
        self.assertEqual(self.open().get("lessons").json()["lessons"],[])
        self.assertEqual(c.get(url+"/impact").json()["legacy_ids"],[7])
        delete = op(expected=4)
        job = c.request("DELETE",url,json=delete).json()["job_id"]
        self.assertEqual(c.get(url).status_code,404)
        c = self.open()
        self.assertEqual(c.get("status").json()["jobs"],[job])
        self.assertEqual(c.get(f"jobs/{job}").json()["status"],"pending")
        self.assertEqual(c.post(f"jobs/{job}/cleanup",json=op()).json()["status"],"done")
        self.assertEqual(c.request("DELETE",url,json=delete).json()["job_id"],job)
        self.assertEqual(c.get("items").json()["total"],0)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(migrate(db)["rows"],dict(memories=1,lessons=1))
            self.assertEqual(db.execute("SELECT id FROM lessons").fetchall(),[(9,)])
            self.assertFalse(db.execute("SELECT 1 FROM memory_revisions WHERE body<>''").fetchone())
            self.assertFalse(db.execute("SELECT 1 FROM memory_candidates WHERE draft_json<>'{}'").fetchone())

    def test_reject_and_atomic_reservation(self):
        c = self.client
        cid = c.post("items",json=draft(legacy_id=7)).json()["candidate_id"]
        self.assertEqual(c.post("items",json=draft("争用",legacy_id=7)).status_code,409)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memory_objects").fetchone()[0],1)
        url = f"candidates/{cid}/decisions"
        self.assertEqual(c.post(url,json=op(decision="reject",expected=0)).status_code,200)
        self.assertEqual(c.post(url,json=op(decision="approve",expected=0)).status_code,409)
        self.assertEqual(c.get("status").json()["unassigned"],[7,9])
        self.assertEqual(c.get("candidates").json()["candidates"],[])
        self.assertEqual(c.get("lessons").json()["lessons"],[])

    def test_scope_and_compatibility_delete(self):
        c = self.client
        item = self.publish()
        other = self.open("other")
        self.assertEqual(other.get(f"items/{item}").status_code,404)
        self.assertEqual(other.get("lessons").json()["lessons"],[])
        self.assertFalse(other.delete("lessons/7").json()["ok"])
        self.assertEqual(other.post("items",json=dict(draft(),project="local")).status_code,422)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO legacy_map VALUES('other','lessons',7,'quarantined',NULL)")
        self.assertEqual(c.delete("lessons/7").status_code,409)
        self.assertEqual(c.get("lessons").json()["lessons"],[])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM legacy_map WHERE source_id='other'")
            db.execute("UPDATE memory_revisions SET review_due_ms=1")
        self.assertEqual(c.get("lessons").json()["lessons"],[])
        self.assertTrue(c.delete("lessons/7").json()["ok"])
        self.assertEqual(c.get(f"items/{item}").status_code,404)
        self.assertFalse(c.delete("lessons/7").json()["ok"])

    def test_concurrent_review(self):
        c = self.client
        cid = c.post("items",json=draft()).json()["candidate_id"]
        def decide(action):
            return c.post(f"candidates/{cid}/decisions",json=op(decision=action,expected=0)).status_code
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(decide,["approve","reject"])),[200,409])
        self.assertEqual(c.get("candidates").json()["candidates"],[])

    def test_memory_interface_version_and_counts(self):
        result = self.client.get("status").json()
        self.assertEqual(result["api_version"],1)
        self.assertEqual(result["quarantined"],{"memories":1,"lessons":2})
        self.assertEqual(result["unassigned"],[7,9])

    def test_switch(self):
        os.environ["ODELE_MEMORY_MODE"] = "legacy"
        self.assertEqual(self.open().get("lessons").status_code,503)
        self.path = self.path.with_name("legacy.db")
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA+"INSERT INTO lessons(id,signal) VALUES(3,'old-only');")
        c = self.open()
        self.assertEqual(c.get("lessons").json()["lessons"][0]["signal"],"old-only")
        self.assertTrue(c.delete("lessons/3").json()["ok"])
        self.assertEqual(c.post("items",json=draft()).status_code,503)
        os.environ["ODELE_MEMORY_MODE"] = "p1"
        self.assertEqual(self.open().get("lessons").status_code,503)

    def test_legacy_cleanup_rollback_and_retry(self):
        c = self.client
        item = self.publish()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript("""CREATE TRIGGER stop_cleanup BEFORE DELETE ON lessons
                BEGIN SELECT RAISE(ABORT,'interrupted'); END;""")
        self.assertEqual(c.delete("lessons/7").status_code,409)
        self.assertEqual(c.get("items").json()["total"],0)
        self.assertEqual(c.get("lessons").json()["lessons"],[])
        job = self.open().get("status").json()["jobs"][0]
        with closing(sqlite3.connect(self.path)) as db, db:
            self.assertEqual(db.execute("SELECT body FROM memory_revisions WHERE item_id=?",
                                        (item,)).fetchone()[0],"新内容")
            self.assertEqual(db.execute("SELECT status FROM legacy_map WHERE legacy_id=7").fetchone()[0],"mapped")
            db.execute("DROP TRIGGER stop_cleanup")
        self.assertEqual(c.post(f"jobs/{job}/cleanup",json=op()).status_code,200)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(migrate(db)["rows"]["lessons"],1)

    def test_preference_version_and_pending_mapping(self):
        c = self.client
        data = op(kind="preference",logical_key="style",claim="简洁",expected=0)
        item = c.post("items",json=data).json()["item_id"]
        self.assertEqual(c.post("items",json=dict(data,operation_id="again")).status_code,409)
        changed = dict(data,operation_id="edit",claim="详细",expected=1)
        self.assertEqual(c.post("items",json=changed).json()["item_id"],item)
        self.assertEqual(c.get("items?kind=preference&limit=1").json()["items"][0]["body"],"详细")
        self.assertEqual(c.post("items",json=draft()).status_code,200)
        self.assertEqual(c.post("items",json=draft(legacy_id=7)).status_code,409)
        self.assertEqual(c.get("candidates").json()["candidates"][0]["legacy_ids"],[])

    def test_legacy_entry_points_and_session_guard(self):
        # Run imports in an isolated interpreter: settings initializes its own DB at import.
        import subprocess
        import sys
        code = """
import backend.app as _ba
_ba._init_console()
manager, app = _ba.manager, _ba.app
from backend.memory.contracts import Start, ConflictError
from backend.memory.api import Operation
from backend.memory.runtime import RunService
from backend.memory.transaction import Store
from backend.memory.working import Step
from backend.manager import Session
from agent import memory
from agent.knowledge import search_memories
from fastapi.testclient import TestClient
assert manager.memory_mode=='p1'
assert not memory.search_lessons('raw') and not memory.list_lessons()
assert not memory.delete_lesson(7)
assert memory.add_lesson('a','b','c')['status']=='rejected'
assert not manager.list_memories() and not manager.search_memories('old-only')
assert not search_memories('old-only')
session=Session({},'example','misc')
manager.sessions.append(session)
manager.save()
service=RunService(Store(manager.path),'local')
run=service.start(Operation(operation_id='start').write(),Start('local',session.id,'input'),
                  (Step('one','v1'),),goal_ref='g')
manager.save()
with TestClient(app) as client:
    assert client.post(f'/api/sessions/{session.id}/delete').status_code==409
    assert session in manager.sessions
    signal=dict(operation_id='feedback',run_id=run,target_kind='run',target_id=run,kind='missing')
    first=client.post('/api/memory/feedback',json=signal)
    assert first.status_code==200,first.text
    assert first.json()==client.post('/api/memory/feedback',json=signal).json()
    assert manager.memory_count()==1
    assert manager._db.execute('PRAGMA foreign_key_check').fetchall()==[]
manager._db.close()
"""
        self.publish()
        result = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[2],
                                env=dict(os.environ, ODELE_DB=str(self.path),ODELE_MEMORY_PROJECT="local"),
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode,0,result.stderr)

    def test_recovery_keeps_management_and_stops_compatibility(self):
        item = self.publish()
        with patch.dict(os.environ, ODELE_MEMORY_MODE="recovery"):
            c = self.open()
            self.assertEqual(c.get("status").json()["mode"], "recovery")
            self.assertEqual(c.get("lessons").json()["lessons"], [])
            self.assertEqual(c.delete("lessons/7").status_code, 503)
            self.assertEqual(c.post(f"items/{item}/revoke",json=op(expected=1)).status_code,200)
        self.assertEqual(self.open().get("lessons").json()["lessons"], [])

    def attach_read(self, item):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("INSERT INTO sessions(id) VALUES(1)")
            db.execute("INSERT INTO memory_scopes VALUES('run','run',0)")
            db.execute("""INSERT INTO runs(run_id,project_id,session_id,mode,status,input_revision,started_ms)
                          VALUES('run','local',1,'new','running','v1',0)""")
            db.execute("INSERT INTO node_attempts VALUES('a','run','wave','a','reader','[]','running')")
            db.execute("""INSERT INTO memory_reads SELECT 'rd','run','a','req',head_revision_id,
                       'validated','context',0 FROM memory_items WHERE item_id=?""",(item,))

    def test_feedback_suspension_and_recheck(self):
        c = self.client
        item = self.publish()
        self.attach_read(item)
        payload = op(run_id="run",target_kind="read",target_id="rd",kind="incorrect")
        self.assertEqual(self.open("other").get("feedback").json()["total"],0)
        self.assertNotIn("新内容",c.get("feedback").text)
        self.assertEqual(c.get("feedback").json()["coverage"]["validated"]["unrated"],1)
        result = c.post("feedback",json=payload)
        self.assertEqual(result.status_code,200)
        self.assertEqual(c.post("feedback",json=payload).json(),result.json())
        self.assertEqual(c.post("feedback",json=dict(payload,kind="helpful")).status_code,409)
        self.assertEqual(c.get("lessons").json()["lessons"],[])
        self.assertEqual(c.get(f"items/{item}").json()["state"],"suspended")
        report = c.get("feedback").json()
        self.assertEqual(report["coverage"],dict(validated=dict(total=1,unrated=0,rated=1,coverage=1)))
        self.assertEqual(report["signals"][0]["n"],1)
        self.assertEqual(c.post(f"items/{item}/recheck",json=op(expected=2)).status_code,200)
        self.assertEqual(len(c.get("lessons").json()["lessons"]),1)

    def test_feedback_not_transferred_to_new_revision(self):
        c = self.client
        item = self.publish()
        self.attach_read(item)
        cid = c.post("items",json=draft("corrected")).json()["candidate_id"]
        joint = c.get("candidates").json()["candidates"][0]["dispute"]["snapshot"]
        self.assertEqual(c.post(f"candidates/{cid}/decisions",
                                json=op(decision="correct",expected=0,target=item,version=2,joint=joint)).status_code,200)
        for kind in ("helpful","irrelevant","incorrect"):
            label = op(run_id="run",target_kind="read",target_id="rd",kind=kind)
            self.assertEqual(c.post("feedback",json=label).status_code,200)
        detail = c.get(f"items/{item}").json()
        self.assertEqual((detail["state"],detail["lock_version"]),("active",3))
        self.assertEqual(len(detail["revisions"][0]["evidence"]),1)
        self.assertEqual(c.get("feedback").json()["reads"][0]["revision_no"],1)
        self.assertTrue(c.delete("lessons/7").json()["ok"])
        self.assertEqual(c.get("feedback").json()["reads"],[])
        self.assertEqual(c.post("feedback",json=dict(label,operation_id="after-delete")).status_code,404)

    def test_delivery_needs_exact_validated_request(self):
        from .api import Operation
        from .contracts import ConflictError
        from .feedback import record_delivery
        from .transaction import Store

        item = self.publish()
        self.attach_read(item)
        c = self.client
        rid = c.get(f"items/{item}").json()["revision_id"]
        write = Operation(operation_id="dispatch").write()
        args = (Store(self.path),"local",write,"run","req")
        with self.assertRaises(ConflictError):
            record_delivery(*args,{rid:100,"unvalidated":5})
        record_delivery(*args,{rid:100})
        record_delivery(*args,{rid:100})
        with self.assertRaises(ConflictError):
            record_delivery(*args,{rid:200})
        summary = c.get("feedback").json()
        self.assertEqual(summary["coverage"]["sent"]["total"],1)
        self.assertEqual(summary["coverage"]["validated"]["total"],1)
        self.assertEqual(summary["total"],2)

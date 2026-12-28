"""Ordinary session boundary tests. Only synthetic reports and local processes."""
from contextlib import closing
import json
import multiprocessing as mp
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from backend.controller import Controller
from backend.db import SCHEMA
from backend.manager import Manager, Session
from scripts.migrate_memory import migrate
from .contracts import ConflictError
from .working import Step


def fake_model(pipe):
    with pipe:
        for key in iter(pipe.recv,None):
            pipe.send((key,"checked-"+key))


def mock_launch(session,*,credentials=None):
    session.state.update(status="running",done=False)


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.tmp)/"ordinary.db"
        self.enterContext(patch.dict(os.environ,ODELE_DB=str(self.path),ODELE_MEMORY_MODE="auto",
                                     ODELE_MEMORY_PROJECT="demo",DEEPSEEK_API_KEY="",CTF_API_KEY=""))
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA)
            migrate(db)
        self.enterContext(patch.object(Session,"start",mock_launch))
        self.m = Manager(self.path)
        self.addCleanup(lambda:self.m.close())

    def reopen(self):
        self.m.close()
        self.m = Manager(self.path)
        return self.m.sessions[0]

    def agent(self):
        ctx = mp.get_context("spawn")
        host,child = ctx.Pipe()
        proc = ctx.Process(target=fake_model,args=(child,))
        proc.start()
        child.close()
        def stop():
            if proc.is_alive():
                proc.kill()
            proc.join()
            proc.close()
            host.close()
        self.addCleanup(stop)
        return proc,host

    def exercise(self,parallel):
        session = self.m.new_pending_session({},"reports","misc")
        steps = (Step("a","1"),Step("b","1",() if parallel else ("a",)),Step("total","1",("a","b")))
        run = self.m.start_attempt(session,{"context":"original"},"new",steps=steps)
        proc,peer = self.agent()
        second,other = self.agent() if parallel else (proc,peer)
        version = self.m.checkpoint_step(session,run,1,"a","begin")
        peer.send("a")
        if parallel:
            version = self.m.checkpoint_step(session,run,version,"b","begin")
            other.send("b")
        self.assertTrue(peer.poll(10))
        key,artifact = peer.recv()
        version = self.m.checkpoint_step(session,run,version,key,"confirm",artifact)
        session.transcript.append(dict(type="note",text="private display only"))
        session.state["writeup"] = "old summary"
        if not parallel:
            version = self.m.checkpoint_step(session,run,version,"b","begin")
            other.send("b")
        self.m.save()
        second.kill()
        second.join(5)
        self.assertIsNotNone(second.exitcode)
        session = self.reopen()
        self.assertFalse(session._loaded)
        p = self.m.session_progress(session)
        self.assertEqual([s["status"] for s in p["steps"]],["confirmed","review","pending"])
        self.assertEqual(p["status"],"interrupted")
        with self.assertRaises(ConflictError):
            self.m.start_attempt(session,session.spec,"resume",expected=(run,version-1))
        resumed = self.m.start_attempt(session,session.spec,"resume",expected=(run,version),text="fresh note")
        self.assertNotEqual(resumed,run)
        self.assertNotIn("old summary",json.dumps(session.spec))
        self.assertFalse(session.transcript)
        self.assertEqual(session.state["review_inputs"],["fresh note"])
        saved = self.m._db.execute("SELECT transcript_json FROM run_transcripts WHERE run_id=?",(run,)).fetchone()
        self.assertEqual(json.loads(saved[0]),[dict(type="note",text="private display only")])
        p = self.m.session_progress(session,history=True)
        self.assertEqual((p["parent_version"],p["archives"][0]["events"]),(version,1))
        self.assertEqual([s["status"] for s in p["steps"]],["confirmed","review","pending"])
        with self.assertRaises(ConflictError):
            self.m.checkpoint_step(session,run,version,"b","confirm","late")
        with self.assertRaises(ConflictError):
            self.m.checkpoint_step(session,resumed,1,"b","begin")
        v = self.m.checkpoint_step(session,resumed,1,"b","reset_reviewed")
        _,peer = self.agent()
        for key in ("b","total"):
            self.assertEqual(self.m.session_progress(session)["ready"],[key])
            v = self.m.checkpoint_step(session,resumed,v,key,"begin")
            peer.send(key)
            self.assertTrue(peer.poll(10))
            name,ref = peer.recv()
            v = self.m.checkpoint_step(session,resumed,v,name,"confirm",ref)
        session.state.update(status="solved",done=True)
        self.m.save()
        self.assertEqual(self.m.session_progress(session)["status"],"completed")
        self.assertTrue(Controller(self.m).retry_session(session.id))
        p = self.m.session_progress(session,history=True)
        self.assertEqual(p["mode"],"retry")
        self.assertIsNone(p["parent_version"])
        self.assertEqual([s["status"] for s in p["steps"]],["pending"]*3)
        self.assertEqual(session.spec,{"context":"original"})
        self.assertFalse(session.state["messages"])
        self.assertEqual(len(p["archives"]),2)
        self.m.stop(session)
        self.m.delete(session)
        self.assertEqual(self.m._db.execute("SELECT count(*) FROM run_transcripts").fetchone()[0],0)
        self.assertFalse(self.m._db.execute("PRAGMA foreign_key_check").fetchall())

    def test_single(self):
        self.exercise(False)

    def test_team(self):
        self.exercise(True)

    def test_archive_failure(self):
        s = self.m.new_session({"context":"base"},"reports","misc")
        s.state.update(status="failed",done=True)
        s.transcript.append({"text":"old"})
        self.m.save()
        s = self.reopen()
        self.m._db.executescript("""CREATE TRIGGER fail BEFORE INSERT ON run_transcripts
            BEGIN SELECT RAISE(ABORT,'test'); END;""")
        with self.assertRaises(ConflictError):
            Controller(self.m).retry_session(s.id)
        self.assertEqual(s.transcript,[{"text":"old"}])
        self.assertEqual(self.m._db.execute("SELECT count(*) FROM runs").fetchone()[0],1)
        self.assertEqual(self.m._db.execute("SELECT count(*) FROM run_transcripts").fetchone()[0],0)
        self.assertEqual(json.loads(self.m._db.execute("SELECT transcript FROM sessions").fetchone()[0]),s.transcript)

    def test_old_session_has_no_invented_progress(self):
        s = Session({"prior_attempts":"old","context":"base\n\n[用户补充] stale"},"reports","misc")
        s.transcript.append({"text":"old"})
        s.state.update(status="failed",done=True)
        self.m.sessions.append(s)
        self.m.save()
        s = self.reopen()
        self.assertTrue(Controller(self.m).guidance_session(s.id,"fresh"))
        p = self.m.session_progress(s,history=True)
        self.assertEqual(p["mode"],"retry")
        self.assertEqual(p["archives"][0]["events"],1)
        self.assertNotIn("prior_attempts",s.spec)
        self.assertEqual(s.spec["context"],"base\n\n[用户补充] fresh")
        self.assertEqual(self.m._db.execute("SELECT count(*) FROM checkpoints WHERE run_id=?",
                         (p["archives"][0]["run_id"],)).fetchone()[0],0)

    def test_terminal_status_without_done_and_changed_input(self):
        s = self.m.new_pending_session({},"reports","misc")
        rid = self.m.start_attempt(s,{},"new",steps=(Step("a","1"),Step("b","1")))
        v = 1
        for key in ("a","b"):
            v = self.m.checkpoint_step(s,rid,v,key,"begin")
            v = self.m.checkpoint_step(s,rid,v,key,"confirm","saved-"+key)
        s.state.update(status="solved",done=False)
        self.m.save()
        s = self.reopen()
        self.assertEqual(self.m.session_progress(s)["status"],"interrupted")
        self.m.start_attempt(s,{},"resume",steps=(Step("a","2"),Step("b","1")))
        self.assertEqual([p["status"] for p in self.m.session_progress(s)["steps"]],["review","confirmed"])

    def test_failure_after_archive_insert_is_atomic(self):
        s = self.m.new_session({},"reports","misc")
        s.transcript.append({"text":"saved"})
        s.state.update(status="failed",done=True)
        self.m.save()
        self.m._db.executescript("""CREATE TRIGGER fail BEFORE INSERT ON checkpoints
            BEGIN SELECT RAISE(ABORT,'test'); END;""")
        with self.assertRaises(ConflictError):
            Controller(self.m).retry_session(s.id)
        self.assertEqual(self.m._db.execute("SELECT count(*) FROM run_transcripts").fetchone()[0],0)
        self.assertEqual(self.m._db.execute("SELECT count(*) FROM runs").fetchone()[0],1)
        s = self.reopen()
        self.assertEqual(self.m.load_transcript(s),[{"text":"saved"}])

    def test_launch_failure_keeps_archive_and_allows_new_attempt(self):
        s = self.m.new_session({},"reports","misc")
        s.transcript.append({"text":"before"})
        s.state.update(status="failed",done=True)
        self.m.save()
        def fail(session,**kwargs):
            session._proc = mp.get_context("spawn").Process()
            raise OSError("cannot spawn")
        with patch.object(Session,"start",fail),self.assertRaises(OSError):
            Controller(self.m).retry_session(s.id)
        p = self.m.session_progress(s,history=True)
        self.assertEqual(p["status"],"failed")
        self.assertEqual(p["archives"][0]["events"],1)
        self.assertTrue(Controller(self.m).retry_session(s.id))

    def test_http_preview_and_stale_retry(self):
        self.m.close()  # transfer exclusive ownership to the subprocess
        import subprocess
        import sys
        code = """
from unittest.mock import patch
from fastapi.testclient import TestClient
import backend.app as _ba
_ba._init_console()
app, manager = _ba.app, _ba.manager
from backend.manager import Session
from backend.memory.test_lifecycle import mock_launch
with TestClient(app) as client:
    with patch.object(Session,"start",mock_launch):
        s=manager.new_session({"context":"base"},"demo","misc")
        url=f"/api/sessions/{s.id}"
        s.transcript.append({"text":"archive-private"})
        s.state.update(done=True,status="failed")
        manager.save()
        first=client.get(url).json()
        cp=first["progress"]
        assert first["isolated_retry"] and cp["steps"][0]["status"]=="review"
        assert "archive-private" not in str(first)
        body={"checkpoint":{"run_id":cp["run_id"],"version":cp["version"]}}
        assert client.post(url+"/guidance",json=dict(body,text="new")).status_code==200
        second=client.get(url+"?reviews=true").json()
        assert second["progress"]["mode"]=="resume" and second["progress"]["archives"][0]["events"]==1
        assert "archive-private" not in str(second)
        s.state.update(status="failed",done=True)
        manager.save()
        assert client.post(url+"/retry",json=body).status_code==409
        cp=second["progress"]
        assert client.post(url+"/retry",json={"checkpoint":{"run_id":cp["run_id"],"version":cp["version"]}}).status_code==200
        assert s.spec=={"context":"base"}
        assert client.get(url).json()["progress"]["mode"]=="retry"
"""
        result = subprocess.run([sys.executable,"-c",code],cwd=Path(__file__).resolve().parents[2],
                                env=dict(os.environ,ODELE_DB=str(self.path)),capture_output=True,text=True,timeout=25)
        self.assertEqual(result.returncode,0,result.stderr)


def abrupt_mock_worker(spec,events,guidance,approvals,replies,solve_memory=None):
    events.put({"type":"note","text":"last model response"})
    events.close()
    events.join_thread()
    os._exit(23)


class SessionExitTest(unittest.TestCase):
    def test_lost_terminal_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"offline.db"
            with closing(sqlite3.connect(path)) as db:
                db.executescript(SCHEMA)
                migrate(db)
            with patch.dict(os.environ,ODELE_MEMORY_MODE="auto",ODELE_DB=str(path)), \
                    patch("backend.manager.worker_main",abrupt_mock_worker),closing(Manager(path)) as m:
                s = m.new_session({},"reports","misc")
                s._proc.join(15)
                self.assertEqual(s._proc.exitcode,23)
                m.drain_all()
                self.assertTrue(s.state["done"])
                self.assertEqual(m.session_progress(s)["status"],"interrupted")
                self.assertEqual(s.transcript,[{"type":"note","text":"last model response"}])
                s._proc.close()
            with closing(Manager(path)) as m:
                s = m.sessions[0]
                self.assertEqual(m.session_progress(s)["steps"][0]["status"],"review")
                self.assertEqual(m.load_transcript(s)[0]["text"],"last model response")

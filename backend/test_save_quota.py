"""Incremental SQLite saves and quota cache checks with synthetic accounts."""
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from backend.controller import Controller
from backend.manager import Manager, Session


class SaveTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "local.db"
        self.open_manager()
        self.a, self.b = [Session({}, name, "misc") for name in ("a", "b")]
        for s in (self.a, self.b):
            s.state.update(status="failed", done=True)
            s.transcript.append({"type": "note", "text": s.title})
        self.m.sessions.extend([self.a, self.b])
        self.m.new_folder("keep")

    def open_manager(self):
        self.m = Manager(self.path)
        self.addCleanup(self.m.close)

    def test_clean_save_and_rename(self):
        db = self.m._db
        before = db.total_changes
        stamp = self.b.updated_at
        with patch("backend.manager.json.dumps", wraps=json.dumps) as dumps:
            self.m.save()
            self.assertEqual(db.total_changes, before)
            self.m.rename(self.a, "changed")
            self.assertFalse(any(isinstance(call.args[0], list) for call in dumps.call_args_list))
        self.assertEqual(db.total_changes, before + 1)
        self.assertEqual(self.b.updated_at, stamp)
        self.assertEqual(db.execute("SELECT title FROM sessions WHERE id=?", (self.a.id,)).fetchone()[0],
                         "changed")

    def test_lazy_load_and_nested_edits(self):
        self.m.close()
        self.open_manager()
        a, b = self.m.sessions
        db = self.m._db
        before = db.total_changes
        self.m.load_transcript(a)
        self.m.save()
        self.assertEqual(db.total_changes, before)
        a.transcript.append({"text": "added"})
        b.state["messages"].append({"text": "nested"})
        b.spec["context"] = "edited"
        self.m.save()
        self.assertFalse(b._loaded)
        self.m.close()
        self.open_manager()
        a, b = self.m.sessions
        self.assertEqual(self.m.load_transcript(a)[-1]["text"], "added")
        self.assertEqual(self.m.load_transcript(b)[0]["text"], "b")
        self.assertEqual(b.state["messages"][0]["text"], "nested")
        self.assertEqual(b.spec["context"], "edited")

    def test_rollback_does_not_mark_clean(self):
        db = self.m._db
        db.execute("CREATE TRIGGER fail BEFORE UPDATE ON sessions WHEN NEW.title='bad' "
                   "BEGIN SELECT RAISE(ABORT, 'test'); END")
        original = self.a.updated_at
        self.a.title, self.b.title = "new", "bad"
        with self.assertRaises(sqlite3.IntegrityError):
            self.m.save()
        self.assertEqual(self.a.updated_at, original)
        self.b.title = "ok"
        self.m.save()
        self.assertEqual(db.execute("SELECT title FROM sessions ORDER BY id").fetchall(),
                         [("new",), ("ok",)])

    def test_folder_recreate_and_noop(self):
        self.m.delete_folder("keep")
        self.assertTrue(self.m.new_folder("keep"))
        self.assertEqual(self.m._db.execute("SELECT name FROM folders").fetchall(), [("keep",)])
        changes = self.m._db.total_changes
        self.m.save()
        self.assertEqual(self.m._db.total_changes, changes)

    def test_reset_replaces_same_size_history(self):
        self.a.reset({})
        self.a.transcript.append({"text": "replacement"})
        self.m.save()
        row = self.m._db.execute("SELECT transcript FROM sessions WHERE id=?", (self.a.id,)).fetchone()
        self.assertEqual(json.loads(row[0]), self.a.transcript)


class QuotaTests(TestCase):
    def setUp(self):
        self.tokens = ["fixture-a"]
        self.enterContext(patch("backend.controller.list_tokens", side_effect=lambda: list(self.tokens)))
        self.enterContext(patch("backend.controller.settings.tokens", side_effect=lambda: list(self.tokens)))
        self.client = self.enterContext(patch("backend.controller.PlatformClient"))
        self.client.return_value.whoami.return_value = {
            "quotas": {"max_environments": 1, "active_environments": 1}}
        self.ctrl = Controller(Mock(memory_mode="offline", sessions=[]))

    def test_replace_and_force(self):
        self.assertTrue(self.ctrl.token_statuses()[0]["quota_full"])
        self.tokens[:] = ["fixture-b"]
        self.client.return_value.whoami.return_value["quotas"] = {
            "max_environments": 1, "active_environments": 0}
        self.assertFalse(self.ctrl.token_statuses()[0]["quota_full"])
        self.ctrl.token_statuses()
        self.assertEqual(self.client.call_count, 2)
        self.ctrl.token_statuses(refresh=True)
        self.assertEqual(self.client.call_count, 3)
        self.assertNotIn("fixture-b", self.ctrl._quota_cache)

    def test_retry_after_failure(self):
        self.client.return_value.whoami.side_effect = [RuntimeError("offline"), {
            "quotas": {"max_environments": 1, "active_environments": 1}}]
        self.ctrl.token_statuses()
        self.assertTrue(self.ctrl.token_statuses()[0]["quota_full"])
        self.assertEqual(self.client.return_value.close.call_count, 2)

    def test_expiry_and_invalidation(self):
        with patch("backend.controller.time") as clock:
            clock.monotonic.return_value = 100
            self.ctrl.token_statuses()
            clock.monotonic.return_value = 129
            self.ctrl.token_statuses()
            self.assertEqual(self.client.call_count, 1)
            clock.monotonic.return_value = 130
            self.ctrl.token_statuses()
            self.assertEqual(self.client.call_count, 2)
            self.ctrl.invalidate_quotas()
            self.ctrl.token_statuses()
            self.assertEqual(self.client.call_count, 3)

    def test_late_reply_cannot_replace_manual_refresh(self):
        started, resume = Event(), Event()

        def whoami():
            if not started.is_set():
                started.set()
                resume.wait(5)
                return {"quotas": {"active_environments": 1, "max_environments": 1}}
            return {"quotas": {"active_environments": 0, "max_environments": 1}}

        self.client.return_value.whoami.side_effect = whoami
        with ThreadPoolExecutor(1) as pool:
            old = pool.submit(self.ctrl.token_statuses)
            try:
                self.assertTrue(started.wait(5))
                self.assertFalse(self.ctrl.token_statuses(refresh=True)[0]["quota_full"])
            finally:
                resume.set()
            self.assertTrue(old.result(timeout=5)[0]["quota_full"])
        self.assertFalse(self.ctrl.token_statuses()[0]["quota_full"])
        self.assertEqual(self.client.call_count, 2)

    def test_refresh_endpoint(self):
        from backend import app
        from fastapi.testclient import TestClient
        with patch.object(app, "controller", self.ctrl):
            client = TestClient(app.app)
            self.addCleanup(client.close)
            for suffix in ("", "", "?refresh=true"):
                self.assertEqual(client.get("/api/tokens/status" + suffix).status_code, 200)
        self.assertEqual(self.client.call_count, 2)

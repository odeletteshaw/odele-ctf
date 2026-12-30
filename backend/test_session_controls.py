"""Offline console regression tests. No model or platform clients."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from backend.controller import Controller
from backend.manager import Manager
from backend.memory.contracts import ConflictError


class SessionControls(TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.manager = Manager(Path(root) / "test.db")
        self.addCleanup(self.manager.close)
        self.enterContext(patch.object(Controller, "_cleanup_stale_envs"))
        self.enterContext(patch.object(Controller, "_cleanup_session_env"))
        self.enterContext(patch("backend.controller.load_team", return_value=[]))
        self.spawn = self.enterContext(patch("backend.manager._CTX.Process", side_effect=self.process))
        self.ctrl = Controller(self.manager)

    @staticmethod
    def process(**kwargs):
        p = Mock(exitcode=None)
        p.is_alive.side_effect = lambda: p.exitcode is None
        p.terminate.side_effect = lambda: setattr(p, "exitcode", -15)
        return p

    def session(self, category="misc", manual=False, status=None):
        s = self.manager.new_session(dict(category=category, manual=manual), category, category)
        s.events = Queue()
        if status:
            s.state.update(status=status, done=True)
            s._proc.exitcode = 0
            self.manager.save()
        return s

    def test_delete_scope(self):
        target = self.session(status="failed")
        keep = [self.session(status="failed"), self.session("web", status="error"),
                self.session(manual=True, status="cancelled"), self.session(status="solved"),
                self.session()]
        for wrong in keep[1:]:
            with self.assertRaises(ConflictError):
                self.ctrl.batch_delete("misc", [target.id, wrong.id])
            self.assertIn(target, self.manager.sessions)
        self.assertEqual(self.ctrl.batch_delete("misc", [target.id]), 1)
        self.assertEqual(self.manager.sessions, keep)
        self.assertEqual({r[0] for r in self.manager._db.execute("SELECT id FROM sessions")},
                         {s.id for s in keep})

    def test_auto_retry_waits_for_exit(self):
        s = self.session()
        old = s._proc
        s.events.put(dict(type="status", status="error", error="TARGET_NOT_FOUND"))
        self.ctrl.step()
        self.assertIs(s._proc, old)
        s.events.put(dict(type="status", status="failed", error="later error"))
        s.events.put(dict(type="__done__"))
        self.ctrl.step()
        self.assertIs(s._proc, old)
        old.exitcode = 0
        self.ctrl.step()
        self.ctrl.step()
        self.assertEqual(self.spawn.call_count, 2)
        self.assertTrue(s.is_running())
        self.assertEqual(self.ctrl._target_gone_retries[s.id], 1)

    def test_concurrent_retries(self):
        s = self.session(status="failed")
        def retry(_):
            try:
                return self.ctrl.retry_session(s.id)
            except ConflictError:
                return False
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sum(pool.map(retry, range(2))), 1)
        self.assertEqual(self.spawn.call_count, 2)

    def test_abrupt_exit(self):
        s = self.session()
        s._proc.exitcode = 1
        self.manager.drain_all()
        self.assertTrue(s.state["done"])
        self.assertFalse(s.is_running())
        self.assertTrue(s.state["error"])
        self.assertEqual(s.state["status"], "cancelled")

    def test_final_messages_win_over_exit_detection(self):
        s = self.session()
        s._proc.exitcode = 0
        s.events.put(dict(type="status", status="solved"))
        s.events.put(dict(type="__done__"))
        self.manager.drain_all()
        self.assertEqual(s.state["status"], "solved")
        self.assertTrue(s.state["done"])

    def test_late_status_cannot_undo_stop(self):
        s = self.session()
        for status in ("running", "solved", "error"):
            s.events.put(dict(type="status", status=status, error="TARGET_NOT_FOUND"))
        self.ctrl.stop_session(s.id)
        self.ctrl.step()
        self.assertEqual(s.state["status"], "cancelled")
        self.assertTrue(s.state["done"])
        self.assertEqual(self.spawn.call_count, 1)

    def test_direction_stop_interrupts_only_its_current_task(self):
        s, other = self.session(), self.session("web")
        self.ctrl._auto_slots = [dict(direction=x.category, running=True, current=x,
                                      phase="solving") for x in (s, other)]
        self.assertEqual(self.ctrl.stop_direction("misc"), 1)
        self.assertEqual(s.state["status"], "cancelled")
        self.assertFalse(s._proc.is_alive())
        self.assertTrue(other.is_running())


    def test_solved_after_warning_does_not_retry(self):
        s = self.session()
        s.events.put(dict(type="status", status="error", error="TARGET_NOT_FOUND"))
        s.events.put(dict(type="status", status="solved"))
        s.events.put(dict(type="__done__"))
        s._proc.exitcode = 0
        self.ctrl.step()
        self.assertEqual(s.state["status"], "solved")
        self.assertEqual(self.spawn.call_count, 1)

    def test_live_process_blocks_manual_retry_and_delete(self):
        s = self.session()
        s.state.update(status="error", done=True)
        with self.assertRaises(ConflictError):
            self.ctrl.retry_session(s.id)
        with self.assertRaises(ConflictError):
            self.ctrl.batch_delete("misc", [s.id])
        self.assertEqual(self.spawn.call_count, 1)

    def test_delete_endpoint_requires_scope(self):
        from backend import app
        from fastapi.testclient import TestClient
        s = self.session(status="failed")
        path = "/api/sessions/batch_delete"
        with patch.object(app, "controller", self.ctrl):
            # Skip application lifespan, which starts the actual console loop.
            client = TestClient(app.app)
            self.addCleanup(client.close)
            for payload in (None, {}, {"ids": [s.id]}, {"category": "misc", "ids": []},
                            {"category": "misc", "ids": [True]}):
                self.assertEqual(client.post(path, json=payload).status_code, 422)
            self.assertEqual(client.post(path, json=dict(category="web", ids=[s.id])).status_code, 409)
            result = client.post(path, json=dict(category="misc", ids=[s.id]))
            self.assertEqual(result.json(), {"deleted": 1})

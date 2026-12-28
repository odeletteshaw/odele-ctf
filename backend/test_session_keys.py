"""Offline checks for the boundary between persisted sessions and worker credentials."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from agent import config
from backend import db
from backend.manager import Manager, Session
from backend.session_tokens import MissingSessionToken, token_ref
from backend.worker import worker_main


class SessionKeys(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "sessions.db"
        # The controller imports the application's default settings singleton.
        with patch.object(db, "DEFAULT_PATH", root / "default.db"):
            from backend.controller import Controller
            from backend.settings import Settings
        self.restore_cleanup = Controller._cleanup_stale_envs
        self.enterContext(patch.object(Controller, "_cleanup_stale_envs"))
        client = self.enterContext(patch("backend.controller.PlatformClient"))
        self.addCleanup(client.assert_not_called)
        self.controller = Controller
        self.settings = Settings(self.path)
        self.addCleanup(self.settings.close)
        self.settings.set("ctf2_tokens", ["fixture"])
        self.settings.set("api_key", "sample-primary")
        self.settings.set("llm_keys", ["sample-one", "sample-two"])
        self.settings.set_llm_key_directions({"misc": 1})
        self.enterContext(patch("backend.settings.settings", self.settings))
        self.enterContext(patch("backend.controller.settings", self.settings))
        self.enterContext(patch("backend.controller.load_team", return_value=[]))
        self.process = self.enterContext(patch("backend.manager._CTX.Process"))

    def reopen(self):
        manager = Manager(self.path)
        self.addCleanup(manager.close)
        return manager

    def worker_spec(self):
        return self.process.call_args.kwargs["args"][0]

    def persisted(self, session):
        with closing(sqlite3.connect(self.path)) as conn:
            raw, = conn.execute("SELECT spec FROM sessions WHERE id=?", (session.id,)).fetchone()
        self.assertNotIn("llm_api_key", raw)
        self.assertNotIn("sample-", raw)
        return json.loads(raw)

    def test_new_retry_and_continue_use_current_binding(self):
        manager = self.reopen()
        slot = dict(phase="idle", done=0, max=1, direction="misc", token="fixture", token_index=0)
        self.controller(manager)._step_slot(slot)
        session = slot["current"]
        self.assertEqual(self.worker_spec()["llm_api_key"], "sample-one")
        self.assertNotIn("use_direction_key", self.worker_spec())
        self.assertEqual(self.persisted(session), session.spec)
        session.state.update(status="failed", done=True, challenge_id="c", ground_id="g")
        manager.save()
        manager.close()

        self.settings.set_llm_key_directions({"misc": 2})
        manager = self.reopen()
        restored = manager.sessions[0]
        controller = self.controller(manager)
        self.assertTrue(controller.retry_session(restored.id))
        self.assertEqual(self.worker_spec()["llm_api_key"], "sample-two")
        self.assertEqual(self.worker_spec()["challenge_id"], "c")
        self.assertEqual(self.worker_spec()["ground_id"], "g")
        self.assertEqual(self.persisted(restored), restored.spec)

        restored.state.update(status="failed", done=True)
        self.settings.set_llm_key_directions({})
        self.assertTrue(controller.guidance_session(restored.id, "more"))
        self.assertEqual(self.worker_spec()["llm_api_key"], "sample-primary")
        self.assertIn("more", self.persisted(restored)["context"])

    def test_legacy_migration_is_idempotent_and_preserves_lazy_history(self):
        spec = {"llm_api_key": "sample-retired", "context": "旧记录", "other": [1]}
        history = '[{"type":"note","text":"untouched"}]'
        raw = json.dumps(spec).replace("llm_api_key", r"llm_api_\u006bey")
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("""INSERT INTO sessions
                (id,category,spec,state,transcript,created_at,updated_at)
                VALUES (42,'misc',?,?,?,100,200)""", (raw, '{"status":"failed"}', history))
            conn.execute("INSERT INTO sessions(id,spec) VALUES (43,'{broken')")
        manager = self.reopen()
        session = manager.sessions[0]
        self.assertFalse(session._loaded)
        self.assertEqual(self.persisted(session), {
            "context": "旧记录", "other": [1], "use_direction_key": True})
        self.assertEqual(session.spec, self.persisted(session))
        self.assertEqual(manager._db.execute(
            "SELECT transcript,created_at,updated_at FROM sessions WHERE id=42").fetchone(),
            (history, 100, 200))
        self.assertEqual(manager._db.execute("SELECT spec FROM sessions WHERE id=43").fetchone(),
                         ("{broken",))
        with closing(db.connect(self.path)) as check:
            self.assertEqual(check.total_changes, 0)
        self.assertEqual(manager.load_transcript(session), json.loads(history))
        self.assertTrue(self.controller(manager).retry_session(42))
        self.assertEqual(self.worker_spec()["llm_api_key"], "sample-one")
        self.persisted(session)

    def test_both_save_paths_filter_even_late_assignments(self):
        manager = self.reopen()
        spec = {"category": "misc", "llm_api_key": "sample-old"}
        session = manager.new_pending_session(spec, "pending", "misc")
        self.assertNotIn("llm_api_key", session.spec)
        self.assertIn("llm_api_key", spec)
        self.persisted(session)
        manager.start_pending_session(session, spec)
        self.assertEqual(self.worker_spec()["llm_api_key"], "sample-one")
        session.state.update(status="failed", done=True)
        session.spec["llm_api_key"] = "sample-injected"
        manager.save()
        self.persisted(session)
        manager.close()
        restored = self.reopen()
        lazy = restored.sessions[0]
        self.assertFalse(lazy._loaded)
        lazy.spec["llm_api_key"] = "sample-injected"
        restored.save()
        self.persisted(lazy)

    def test_manual_without_binding_and_legacy_null(self):
        manager = self.reopen()
        manual = manager.new_session({"manual": True}, "manual", "misc")
        self.assertNotIn("llm_api_key", self.worker_spec())
        self.assertEqual(self.persisted(manual), {"manual": True})
        old = Session.from_row((7, "misc", "old", None, "failed", None,
                                '{"llm_api_key":null}', "{}", 0, 0))
        self.assertEqual(old.spec, {"use_direction_key": True})
        with patch.object(self.settings, "llm_key_for_direction", return_value=None):
            manual.reset(old.spec)
            manual.start()
            self.assertIsNone(self.worker_spec().get("llm_api_key"))

    def test_recover_interrupted_session_without_rewriting_transcript(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("""INSERT INTO sessions(id,category,status,spec,state,transcript)
                VALUES (5,'misc','running',?,?,?)""",
                (json.dumps({"llm_api_key": "sample-retired", "context": "original"}),
                 '{"status":"running","done":false}', '[{"type":"note","text":"history"}]'))
        manager = self.reopen()
        session = manager.sessions[0]
        self.assertEqual(session.state["status"], "cancelled")
        self.assertTrue(session.state["done"])
        self.assertEqual(self.persisted(session)["context"], "original")
        self.assertEqual(manager.load_transcript(session)[0]["text"], "history")
        self.assertTrue(self.controller(manager).retry_session(session.id))
        self.assertEqual(self.worker_spec()["llm_api_key"], "sample-one")
        self.persisted(session)

    def test_worker_consumes_secret_before_task_dispatch(self):
        seen = []

        def capture(spec, *_, **__):
            seen.append((spec, config.current_provider().api_key))

        with patch("backend.worker._run_session", side_effect=capture):
            worker_main({"llm_api_key": "sample-one", "category": "misc"}, Queue(), Queue())
        self.assertEqual(seen, [({"category": "misc"}, "sample-one")])

    def platform_session(self):
        self.settings.set("ctf2_tokens", ["fixture-main", "fixture-backup"])
        manager = self.reopen()
        controller = self.controller(manager)
        slot = dict(phase="idle", done=0, max=1, direction="misc", token="fixture-main",
                    tokens=self.settings.tokens(), token_index=0)
        controller._step_slot(slot)
        return manager, controller, slot["current"]

    def assert_no_tokens(self, session):
        spec = self.persisted(session)
        self.assertNotIn("ctf2_token", spec)
        self.assertNotIn("tokens", spec)
        self.assertNotIn("fixture-", json.dumps(spec))
        return spec

    def test_platform_pool_reorder_and_retry(self):
        manager, _, session = self.platform_session()
        self.assertEqual(self.assert_no_tokens(session), session.spec)
        self.assertEqual(self.worker_spec()["tokens"], ["fixture-main", "fixture-backup"])
        self.assertNotIn("ctf2_token_ref", self.worker_spec())
        session.state.update(status="failed", done=True, ground_id="g", challenge_id="c")
        manager.save()
        manager.close()
        self.settings.set("ctf2_tokens", ["fixture-backup", "fixture-new", "fixture-main"])
        restored = self.reopen()
        session = restored.sessions[0]
        controller = self.controller(restored)
        self.assertTrue(controller.retry_session(session.id))
        worker = self.worker_spec()
        self.assertEqual((worker["ctf2_token"], worker["token_index"]), ("fixture-main", 2))
        self.assertEqual(worker["tokens"], ["fixture-main", "fixture-backup"])
        self.assertEqual((worker["ground_id"], worker["challenge_id"]), ("g", "c"))
        self.assertEqual(controller._busy_token_indices(), {2})
        self.assert_no_tokens(session)
        session.state.update(status="failed", done=True)
        self.settings.set("ctf2_tokens", ["fixture-main"])
        self.assertTrue(controller.guidance_session(session.id, "continue"))
        self.assertEqual(self.worker_spec()["tokens"], ["fixture-main"])
        self.assert_no_tokens(session)

    def test_legacy_tokens_and_interrupted_environment_cleanup(self):
        self.settings.set("ctf2_tokens", ["fixture-backup", "fixture-main"])
        old = {"ctf2_token": "fixture-main", "token_index": 0,
               "tokens": ["fixture-main", "fixture-backup"], "llm_api_key": "sample-old"}
        raw = json.dumps(old).replace("ctf2_token", r"ctf2_\u0074oken")
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("""INSERT INTO sessions(id,category,status,spec,state,transcript,updated_at)
                VALUES (77,'misc','running',?,?,?,?)""",
                (raw, '{"status":"running","ground_id":"g","challenge_id":"c"}',
                 '[{"type":"note","text":"saved"}]', 4102444800))
        manager = self.reopen()
        session = manager.sessions[0]
        self.assertTrue(session._stale_env)
        self.assertEqual(session.state["status"], "cancelled")
        self.assertEqual(self.assert_no_tokens(session), session.spec)
        with closing(db.connect(self.path)) as check:
            self.assertEqual(check.total_changes, 0)
        controller = self.controller(manager)
        with patch("backend.controller.threading.Thread") as thread:
            self.restore_cleanup(controller)
            self.assertEqual([call.kwargs["args"] for call in thread.call_args_list],
                             [("fixture-main", "g", "c"), ([("fixture-main", "g", "c")],)])
        self.assertEqual(manager.load_transcript(session)[0]["text"], "saved")
        self.assertTrue(controller.retry_session(session.id))
        self.assertEqual(self.worker_spec()["ctf2_token"], "fixture-main")
        self.assertEqual(self.worker_spec()["llm_api_key"], "sample-one")
        self.assert_no_tokens(session)

    def test_removed_primary_does_not_reset_or_use_another_account(self):
        manager, controller, session = self.platform_session()
        session.state.update(status="failed", done=True, challenge_id="c", ground_id="g")
        session.transcript.append({"type": "note", "text": "keep"})
        manager.save()
        self.settings.set("ctf2_tokens", ["fixture-backup"])
        self.process.reset_mock()
        with self.assertRaises(MissingSessionToken):
            controller.retry_session(session.id)
        with self.assertRaises(MissingSessionToken):
            controller.guidance_session(session.id, "continue")
        self.assertEqual(session.transcript[0]["text"], "keep")
        self.assertEqual(session.state["status"], "failed")
        self.process.assert_not_called()
        with patch("backend.controller.threading.Thread") as thread:
            controller._cleanup_session_env(session)
            controller._sweep_leaked_envs()
            self.assertEqual(controller.release_all_envs(), 0)
            thread.assert_not_called()
        self.settings.add_token("fixture-main")
        self.assertTrue(controller.retry_session(session.id))
        self.assertEqual(self.worker_spec()["ctf2_token"], "fixture-main")

    def test_save_filters_loaded_and_lazy_specs(self):
        manager = self.reopen()
        raw = {"ctf2_token": "fixture-main", "tokens": ["fixture-backup"]}
        session = manager.new_pending_session(raw, "pending", "misc")
        self.assert_no_tokens(session)
        self.assertEqual(raw["ctf2_token"], "fixture-main")
        session.state.update(status="failed", done=True)
        session.spec.update(raw)
        manager.save()
        self.assert_no_tokens(session)
        manager.close()
        restored = self.reopen()
        lazy = restored.sessions[0]
        self.assertFalse(lazy._loaded)
        lazy.spec.update(raw)
        restored.save()
        self.assert_no_tokens(lazy)

    def test_backup_environment_owner_survives_restart(self):
        manager, _, session = self.platform_session()
        queue = Queue()

        def fake_team(*args, challenge_ctx, on_event, **kwargs):
            challenge_ctx.update(token="fixture-backup", challenge_id="c", ground_id="g")
            on_event(dict(type="status", status="running", challenge_id="c", ground_id="g"))
            raise RuntimeError("interrupted")

        with patch("agent.team.run_team", side_effect=fake_team), \
             patch("agent.taskbuilder._RUN_ROOT", self.path.parent / "runs"):
            worker_main(self.worker_spec(), queue, Queue())
        events = list(queue.queue)
        self.assertNotIn("fixture-", json.dumps(events))
        for event in events:
            session._apply(event)
        self.assertEqual(session.state["environment_token_ref"], token_ref("fixture-backup"))
        manager.save()
        manager.close()
        restored = self.reopen()
        controller = self.controller(restored)
        with patch.object(controller, "_delete_ctf2_env") as delete:
            self.assertEqual(controller.release_all_envs(), 1)
            delete.assert_called_once_with("fixture-backup", "g", "c")
            self.settings.remove_token(1)
            self.assertEqual(controller.release_all_envs(), 0)
            self.assertEqual(delete.call_count, 1)

    def test_platform_only_migration_and_environment_pool(self):
        with closing(sqlite3.connect(self.path)) as conn, conn:
            conn.execute("DELETE FROM settings WHERE key='ctf2_tokens'")
            for number, spec in enumerate([
                {"ctf2_token": "fixture-main", "challenge_id": "c", "ground_id": "g"},
                {"tokens": ["fixture-backup"]},
                {"manual": True, "description": "unchanged"},
            ], 1):
                conn.execute("INSERT INTO sessions(id,category,spec,state) VALUES (?,'misc',?,?)",
                             (number, json.dumps(spec), '{"status":"failed"}'))
        with patch.dict(os.environ, {"CTF2_AGENT_TOKEN_0": "fixture-backup",
                                     "CTF2_AGENT_TOKEN_1": "fixture-main"}, clear=True):
            manager = self.reopen()
            primary, backup, manual = manager.sessions
            self.assertEqual(self.assert_no_tokens(primary)["ctf2_token_ref"], token_ref("fixture-main"))
            self.assertEqual(self.assert_no_tokens(backup)["token_refs"], [token_ref("fixture-backup")])
            self.assertEqual(self.persisted(manual), {"manual": True, "description": "unchanged"})
            controller = self.controller(manager)
            with patch.object(controller, "_delete_ctf2_env") as delete:
                self.assertEqual(controller.release_all_envs(), 1)
                delete.assert_called_once_with("fixture-main", "g", "c")
            self.assertTrue(controller.retry_session(primary.id))
            self.assertEqual(self.worker_spec()["ctf2_token"], "fixture-main")
            self.assertNotIn("tokens", self.worker_spec())

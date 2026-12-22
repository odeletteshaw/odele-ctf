"""Exercise resource boundaries without contacting an API or opening a socket."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from agent import taskbuilder
from agent.categories.web import workflow


class WebWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(taskbuilder, "_RUN_ROOT", self.root))
        self.client = self.enterContext(patch.object(workflow.web, "new_http_client"))
        self.tools = self.enterContext(patch.object(workflow.web, "web_tools_multi", return_value=[]))
        self.server = Mock()
        self.start = self.enterContext(patch.object(
            workflow, "start_fixture", return_value=(self.server, "http://localhost:1234")))

    def test_local_lifetime(self):
        with patch.object(workflow, "platform", side_effect=AssertionError):
            known, _, _, user, cleanup, ctx = taskbuilder.build_task(
                {"category": "web", "name": "sqli_login", "known_flag": "test"})
        self.addCleanup(cleanup)
        self.assertEqual(known, "test")
        self.assertIsNone(ctx)
        self.assertIn("[0] http://localhost:1234", user)
        self.assertFalse(self.tools.call_args.kwargs["allow_network"])
        self.server.shutdown.assert_not_called()
        cleanup()
        cleanup()
        self.client.return_value.close.assert_called_once()
        self.server.shutdown.assert_called_once()
        self.server.server_close.assert_called_once()
        self.assertFalse(list(self.root.iterdir()))

    def test_partial_build(self):
        self.tools.side_effect = RuntimeError("setup failed")
        with self.assertRaisesRegex(RuntimeError, "setup failed"):
            taskbuilder.build_task({"category": "web", "name": "sqli_login"})
        self.assertFalse(self.tools.call_args.kwargs["allow_network"])
        self.client.return_value.close.assert_called_once()
        self.server.server_close.assert_called_once()
        self.assertFalse(list(self.root.iterdir()))

    def test_manual_tasks_keep_separate_workspaces(self):
        dirs = []
        for label in ("first", "second"):
            url = f"https://{label}.invalid"
            _, _, _, user, cleanup, _ = taskbuilder.build_task(
                {"category": "web", "urls": [url], "description": label})
            self.addCleanup(cleanup)
            self.assertEqual(user, f"Targets:\n[0] {url}\n\nChallenge description: {label}")
            dirs.append(self.tools.call_args.args[2])
        self.start.assert_not_called()
        self.assertNotEqual(*dirs)
        cleanup()
        self.assertTrue(dirs[0].is_dir())
        self.assertFalse(dirs[1].exists())

    def test_non_web_attachment(self):
        source = self.root / "sample.txt"
        source.write_text("sample")
        with patch.object(workflow, "build", side_effect=AssertionError):
            _, _, _, user, cleanup, _ = taskbuilder.build_task(
                {"category": "misc", "known_flag": "test", "attachments": [str(source)]})
        self.addCleanup(cleanup)
        self.assertIn("sample.txt (6 bytes)", user)
        self.client.assert_not_called()
        cleanup()
        self.assertEqual(list(self.root.iterdir()), [source])

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agent import mcp_client as mcp


class ReconnectTests(unittest.TestCase):
    def setUp(self):
        self.client = mcp.McpClient("test")
        transport = self.enterContext(patch.object(mcp, "streamable_http_client"))
        transport.return_value.__aenter__.return_value = (None, None)
        factory = self.enterContext(patch.object(mcp, "ClientSession"))
        self.session = factory.return_value.__aenter__.return_value
        self.session.initialize = AsyncMock()
        self.closed = mcp.SDKError(mcp.CONNECTION_CLOSED, "Connection closed")
        self.ok = SimpleNamespace(is_error=False, content=[])
        self.addCleanup(self.shutdown)

    def shutdown(self):
        conn = self.client._connection
        self.client.close()
        if conn:
            conn._thread.join(2)
            self.assertFalse(conn._thread.is_alive())

    def test_read_reconnects(self):
        self.session.call_tool = AsyncMock(side_effect=[self.closed, self.ok])
        self.assertEqual(self.client.call("ctf2_agent_whoami"), {})
        self.assertEqual(self.session.initialize.await_count, 2)

    def test_no_write_replay(self):
        self.session.call_tool = AsyncMock(side_effect=[self.closed, self.ok])
        with self.assertRaises(mcp.SDKError):
            self.client.call("write")
        self.assertEqual(self.session.call_tool.await_count, 1)
        self.assertEqual(self.client.call("ctf2_agent_whoami"), {})
        self.assertEqual(self.session.initialize.await_count, 2)

    def test_retry_limit(self):
        self.session.list_tools = AsyncMock(side_effect=self.closed)
        with self.assertRaises(mcp.SDKError):
            self.client.list_tools()
        self.assertEqual(self.session.list_tools.await_count, 2)

    def test_other_errors_propagate(self):
        self.session.call_tool = AsyncMock(side_effect=mcp.SDKError(-32602, "invalid"))
        with self.assertRaises(mcp.SDKError):
            self.client.call("ctf2_agent_whoami")
        self.assertEqual(self.session.call_tool.await_count, 1)

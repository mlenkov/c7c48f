import unittest

from mcp import protocol


class AdminDebugToolsVisibilityTest(unittest.TestCase):
    def test_tools_list_hides_admin_tools_for_regular_user(self):
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        res = protocol.dispatch(body, owner="mllenkov")
        names = [t["name"] for t in res["result"]["tools"]]
        self.assertEqual(
            names,
            ["list_integrations", "search_actions", "get_action_knowledge", "execute_action"],
        )
        self.assertFalse(any(name.startswith("admin_") for name in names))

    def test_admin_tool_call_is_hidden_for_regular_user(self):
        body = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "admin_list_accounts", "arguments": {}},
        }
        res = protocol.dispatch(body, owner="mllenkov")
        err = res["result"]["structuredContent"]["error"]
        self.assertEqual(err["code"], "tool_not_found")

    def test_tools_list_shows_admin_tools_for_admin(self):
        body = {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}
        # default admin is demo-owner (MAIS_MCP_ADMIN_OWNERS default)
        res = protocol.dispatch(body, owner="demo-owner")
        names = [t["name"] for t in res["result"]["tools"]]
        self.assertIn("admin_list_accounts", names)
        self.assertIn("admin_get_account", names)
        self.assertIn("admin_list_integrations", names)
        # public tools still present
        self.assertIn("list_integrations", names)

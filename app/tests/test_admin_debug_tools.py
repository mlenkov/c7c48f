import json
import unittest

from auth import users as auth_users
from auth import admins as auth_admins
from mcp import handlers, protocol
from mcp.errors import ToolError
from storage import db
from tests.db_isolation import TemporaryDatabaseTest


def _call(name, arguments, owner):
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    res = protocol.dispatch(body, owner=owner)
    return res["result"]["structuredContent"]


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
        res = protocol.dispatch(body, owner="demo-owner")
        names = [t["name"] for t in res["result"]["tools"]]
        self.assertIn("admin_list_accounts", names)
        self.assertIn("admin_get_account", names)
        self.assertIn("admin_list_integrations", names)
        self.assertIn("list_integrations", names)


class AdminDebugToolsHandlersTest(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        # seed admin and regular user
        db.execute(
            "INSERT INTO users(owner,login,email,name,status,created_at,updated_at,role,password_hash) VALUES(?,?,?,?,?,?,?,?,?)",
            ("demo-owner", "demo-owner", "", "Demo Owner", "active", "2026-01-01T00:00:00Z", "2026-01-01T00:00:00Z", "owner", "pbkdf2:hash"),
        )
        db.execute(
            "INSERT INTO users(owner,login,email,name,status,created_at,updated_at,role,password_hash) VALUES(?,?,?,?,?,?,?,?,?)",
            ("mllenkov", "mllenkov", "m@example.com", "M L", "active", "2026-01-02T00:00:00Z", "2026-01-02T00:00:00Z", "user", "pbkdf2:secret"),
        )

    def test_admin_can_list_accounts_without_secrets(self):
        res = _call("admin_list_accounts", {}, owner="demo-owner")
        accounts = res["accounts"]
        self.assertTrue(any(a["owner"] == "mllenkov" for a in accounts))
        dumped = json.dumps(res, ensure_ascii=False)
        # no secret values / secret fields
        for forbidden in ('"password_hash"', '"token_ref"', '"access_token"', '"refresh_token"', "pbkdf2:secret", "pbkdf2:hash"):
            self.assertNotIn(forbidden, dumped)

    def test_admin_get_account_unknown_target(self):
        with self.assertRaises(ToolError) as e:
            handlers.admin_get_account({"target_owner": "nope"}, {"owner": "demo-owner"})
        self.assertIn(e.exception.code, ("not_found", "invalid_input"))

    def test_non_admin_get_account_hidden(self):
        body = {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "admin_get_account", "arguments": {"target_owner": "mllenkov"}},
        }
        res = protocol.dispatch(body, owner="mllenkov")
        self.assertEqual(res["result"]["structuredContent"]["error"]["code"], "tool_not_found")

    def test_admin_can_list_integrations_for_target_user(self):
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,token_ref,full_access) VALUES(?,?,?,?,?,?,?)",
            ("11111111-1111-4111-8111-111111111111", "direct", "mllenkov", "Mlk Direct", "12345", "secret-ref", 0),
        )
        res = _call("admin_list_integrations", {"target_owner": "mllenkov"}, owner="demo-owner")
        self.assertEqual(res["target_owner"], "mllenkov")
        direct = [i for i in res["integrations"] if i["integration_id"] == "direct"][0]
        self.assertEqual(len(direct["connections"]), 1)
        self.assertEqual(direct["connections"][0]["label"], "Mlk Direct")
        dumped = json.dumps(res, ensure_ascii=False)
        for forbidden in ('"token_ref"', '"secret-ref"', "secret-ref"):
            self.assertNotIn(forbidden, dumped)

    def test_non_admin_cannot_list_integrations_for_target_user(self):
        body = {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "admin_list_integrations", "arguments": {"target_owner": "mllenkov"}},
        }
        res = protocol.dispatch(body, owner="mllenkov")
        self.assertEqual(res["result"]["structuredContent"]["error"]["code"], "tool_not_found")

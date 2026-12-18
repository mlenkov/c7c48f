"""Task 10 gate: паритет контракта — курсоры, контекст, знание, токены."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mais_mcp import protocol
from mais_mcp.errors import ToolError
from mais_mcp.handlers import decode_cursor, encode_cursor


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse(value: str) -> datetime:
    text = str(value).replace("Z", "+00:00")
    return datetime.fromisoformat(text)


def _keys(value) -> set[str]:
    if isinstance(value, dict):
        found = set(value)
        for item in value.values():
            found |= _keys(item)
        return found
    if isinstance(value, list):
        found: set[str] = set()
        for item in value:
            found |= _keys(item)
        return found
    return set()


class CursorTest(unittest.TestCase):
    def test_cursor_roundtrip(self):
        self.assertEqual(decode_cursor(encode_cursor(42)), 42)
        self.assertEqual(decode_cursor(None), 0)

    def test_invalid_cursor_is_invalid_input(self):
        for bad in ("not-a-cursor", "djE6LTE=", "djI6MA==", "v1:abc"):
            with self.assertRaises(ToolError) as ctx:
                decode_cursor(bad)
            self.assertEqual(ctx.exception.code, "invalid_input")


class _DbTestCase(unittest.TestCase):
    """Изолированная SQLite-база на класс тестов."""

    def setUp(self):
        self.old_env = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_SKIP_LEGACY", "MAIS_MCP_OWNER",
            "MAIS_MCP_API_TOKEN")}
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "parity.sqlite3")
        os.environ["MAIS_MCP_DB_PATH"] = self.db_path
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_OWNER"] = "parity.owner"
        os.environ.pop("MAIS_MCP_API_TOKEN", None)
        from auth.store import STORE

        STORE._knowledge.clear()

    def tearDown(self):
        for key, value in self.old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    @staticmethod
    def call(name: str, arguments: dict) -> dict:
        response = protocol.dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": name, "arguments": arguments}}
        )
        return response["result"]["structuredContent"]


class ListIntegrationsParityTest(_DbTestCase):
    def test_limit_truncates_integrations_and_sets_cursor(self):
        first = self.call("list_integrations", {"limit": 2})
        self.assertEqual(
            [i["integration_id"] for i in first["integrations"]], ["direct", "metrica"]
        )
        self.assertTrue(first["partial"])
        self.assertIsNotNone(first["next_cursor"])
        self.assertEqual(decode_cursor(first["next_cursor"]), 2)

        second = self.call("list_integrations", {"limit": 2, "cursor": first["next_cursor"]})
        self.assertEqual(
            [i["integration_id"] for i in second["integrations"]], ["wordstat", "callibri"]
        )
        self.assertIsNotNone(second["next_cursor"])
        self.assertTrue(second["partial"])

        third = self.call("list_integrations", {"limit": 2, "cursor": second["next_cursor"]})
        self.assertEqual(
            [i["integration_id"] for i in third["integrations"]], ["disk", "audience"]
        )
        self.assertIsNotNone(third["next_cursor"])
        self.assertTrue(third["partial"])

        fourth = self.call("list_integrations", {"limit": 2, "cursor": third["next_cursor"]})
        self.assertEqual(
            [i["integration_id"] for i in fourth["integrations"]], ["max", "vk_ads"]
        )
        self.assertIsNone(fourth["next_cursor"])
        self.assertFalse(fourth["partial"])

    def test_cursor_out_of_range_returns_empty_page(self):
        page = self.call("list_integrations", {"limit": 2, "cursor": encode_cursor(10)})
        self.assertEqual(page["integrations"], [])
        self.assertIsNone(page["next_cursor"])
        self.assertFalse(page["partial"])

    def test_connection_offset_cuts_connections(self):
        from storage import cabinet

        owner = "parity.owner"
        connection_ids = [
            cabinet.add_connection(owner, "direct", f"Direct {n}", {}) for n in range(3)
        ]
        data = self.call("list_integrations", {"connection_offset": 2})
        direct = next(i for i in data["integrations"] if i["integration_id"] == "direct")
        self.assertEqual(len(direct["connections"]), 1)
        self.assertEqual(direct["connections"][0]["connection_id"], connection_ids[2])
        self.assertIsNone(direct["next_connection_offset"])
        self.assertFalse(direct["partial"])

    def test_invalid_cursor_rejected_by_handler(self):
        response = protocol.dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "list_integrations", "arguments": {"cursor": "not-a-cursor"}}}
        )
        error = response["result"]["structuredContent"]["error"]
        self.assertEqual(error["code"], "invalid_input")

    def test_context_has_projects_and_no_secrets(self):
        from storage import cabinet, db

        owner = "parity.owner"
        connection_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,"
            "token_ref,full_access) VALUES(?,?,?,?,?,?,?,0)",
            (connection_id, "callibri", owner, "Callibri", "secret@example.com", None, ""),
        )
        cabinet.update_connection(
            owner, connection_id,
            {"context_md": "Ниша: стоматология", "goals": ["лиды", "записи"]},
        )
        cabinet.create_project(owner, "Клиника", "Стоматология", "Контекст", [connection_id])

        data = self.call("list_integrations", {"include_context": True})
        context = data["context"]
        self.assertEqual(len(context["projects"]), 1)
        project = context["projects"][0]
        self.assertEqual(set(project), {"project_id", "name", "description", "goals"})
        self.assertEqual(project["name"], "Клиника")
        self.assertEqual(project["goals"], ["лиды", "записи"])
        self.assertIsNotNone(context["account_context"])
        self.assertEqual(context["account_context"]["goals"], ["лиды", "записи"])

        dumped = json.dumps(context, ensure_ascii=False).lower()
        self.assertNotIn("secret@example.com", dumped)
        forbidden = {"token", "token_ref", "email", "password", "account_ref", "secret"}
        self.assertFalse(_keys(context) & forbidden)

    def test_context_includes_connection_without_account_meta(self):
        from storage import db

        owner = "parity.owner"
        connection_id = str(uuid.uuid4())
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,"
            "token_ref,full_access) VALUES(?,?,?,?,?,?,?,0)",
            (connection_id, "direct", owner, "Legacy", "legacy@example.com", None, ""),
        )
        data = self.call("list_integrations", {"include_context": True})
        context = data["context"]
        self.assertIsNotNone(context["account_context"])
        account = context["account_context"]["accounts"][0]
        self.assertEqual(account["connection_id"], connection_id)
        self.assertEqual(account["source"], "direct")
        self.assertEqual(account["context_md"], "")
        self.assertEqual(account["goals"], [])
        self.assertEqual(account["validation_state"], "unchecked")

        dumped = json.dumps(context, ensure_ascii=False).lower()
        self.assertNotIn("legacy@example.com", dumped)
        forbidden = {"token", "token_ref", "email", "password", "account_ref", "secret"}
        self.assertFalse(_keys(context) & forbidden)

    def test_context_absent_is_null_with_limitation(self):
        data = self.call("list_integrations", {"include_context": True})
        self.assertEqual(data["context"], {"projects": [], "account_context": None})
        self.assertTrue(
            any("контекст" in note.lower() for note in data["evidence"]["limitations"])
        )


class SearchActionsParityTest(_DbTestCase):
    def test_tags_and_integration_filter(self):
        data = self.call("search_actions", {"query": "calls", "tags": ["calls"]})
        ids = {a["action_id"] for a in data["actions"]}
        self.assertIn("callibri.calls.list", ids)
        self.assertTrue(all(a["integration_id"] == "callibri" for a in data["actions"]))

        direct = self.call(
            "search_actions", {"query": "calls", "integration_id": "direct", "tags": ["calls"]}
        )
        self.assertEqual(direct["actions"], [])

    def test_limit_and_cursor(self):
        first = self.call("search_actions", {"query": "list", "limit": 3})
        self.assertEqual(len(first["actions"]), 3)
        self.assertTrue(first["partial"])
        self.assertIsNotNone(first["next_cursor"])

        second = self.call(
            "search_actions", {"query": "list", "limit": 3, "cursor": first["next_cursor"]}
        )
        first_ids = [a["action_id"] for a in first["actions"]]
        second_ids = [a["action_id"] for a in second["actions"]]
        self.assertFalse(set(first_ids) & set(second_ids))
        self.assertEqual(len(second_ids), 3)

    def test_invalid_cursor_is_invalid_input(self):
        response = protocol.dispatch(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "search_actions",
                        "arguments": {"query": "list", "cursor": "v1:abc"}}}
        )
        error = response["result"]["structuredContent"]["error"]
        self.assertEqual(error["code"], "invalid_input")

    def test_search_is_deterministic(self):
        one = self.call("search_actions", {"query": "campaigns", "limit": 5})
        two = self.call("search_actions", {"query": "campaigns", "limit": 5})
        self.assertEqual(
            [a["action_id"] for a in one["actions"]],
            [a["action_id"] for a in two["actions"]],
        )


class KnowledgeGrantTest(_DbTestCase):
    def test_grant_roundtrip_and_ttl(self):
        from auth.store import STORE
        from storage import db

        owner = "parity.owner"
        STORE.mark_knowledge(owner, "direct.campaigns.list")
        self.assertTrue(STORE.has_knowledge(owner, "direct.campaigns.list"))
        self.assertFalse(STORE.has_knowledge(owner, "direct.campaigns.budget.set"))

        row = db.query_one(
            "SELECT granted_at, expires_at FROM knowledge_grants WHERE owner=? AND action_id=?",
            (owner, "direct.campaigns.list"),
        )
        ttl = _parse(row["expires_at"]) - _parse(row["granted_at"])
        self.assertEqual(ttl, timedelta(hours=1))

    def test_expired_grant_is_removed(self):
        from auth.store import STORE
        from storage import db

        owner = "parity.owner"
        STORE.mark_knowledge(owner, "direct.campaigns.list")
        db.execute(
            "UPDATE knowledge_grants SET expires_at=? WHERE owner=?",
            (_iso(datetime.now(timezone.utc) - timedelta(seconds=1)), owner),
        )
        self.assertFalse(STORE.has_knowledge(owner, "direct.campaigns.list"))
        self.assertIsNone(
            db.query_one(
                "SELECT 1 FROM knowledge_grants WHERE owner=? AND action_id=?",
                (owner, "direct.campaigns.list"),
            )
        )

    def test_legacy_clear_attribute_resets_grants(self):
        from auth.store import STORE

        STORE.mark_knowledge("parity.owner", "direct.campaigns.list")
        STORE._knowledge.clear()
        self.assertFalse(STORE.has_knowledge("parity.owner", "direct.campaigns.list"))


class TokenVerificationTest(_DbTestCase):
    def test_valid_token_sets_last_used_at(self):
        from auth import api_tokens
        from storage import cabinet, db

        created = cabinet.create_token("parity.owner", "agent", days=1)
        self.assertEqual(api_tokens.verify(created["token"]), "parity.owner")
        row = db.query_one(
            "SELECT last_used_at FROM agent_tokens WHERE token_id=?", (created["token_id"],)
        )
        self.assertIsNotNone(row["last_used_at"])

    def test_expired_token_rejected_even_with_api_tokens_row(self):
        from auth import api_tokens
        from storage import cabinet, db

        created = cabinet.create_token("parity.owner", "agent", days=1)
        db.execute(
            "UPDATE agent_tokens SET expires_at=? WHERE token_id=?",
            (_iso(datetime.now(timezone.utc) - timedelta(seconds=1)), created["token_id"]),
        )
        self.assertIsNone(api_tokens.verify(created["token"]))

    def test_revoked_token_rejected(self):
        from auth import api_tokens
        from storage import cabinet

        created = cabinet.create_token("parity.owner", "agent", days=1)
        cabinet.revoke_token("parity.owner", created["token_id"])
        self.assertIsNone(api_tokens.verify(created["token"]))

    def test_legacy_api_token_still_works(self):
        from auth import api_tokens

        token = api_tokens.create("parity.owner", "legacy")
        self.assertEqual(api_tokens.verify(token), "parity.owner")

    def test_env_token_still_works(self):
        from auth import api_tokens

        os.environ["MAIS_MCP_API_TOKEN"] = "env-token"
        os.environ["MAIS_MCP_OWNER"] = "env.owner"
        self.assertEqual(api_tokens.verify("env-token"), "env.owner")
        self.assertIsNone(api_tokens.verify("wrong"))


class SchemaParityTest(unittest.TestCase):
    def test_output_schemas_expose_partial_and_cursor(self):
        from mais_mcp.tools import TOOLS_BY_NAME

        for name in ("list_integrations", "search_actions"):
            schema = TOOLS_BY_NAME[name]["outputSchema"]
            self.assertIn("partial", schema["properties"], name)
            self.assertIn("next_cursor", schema["properties"], name)
        self.assertEqual(len(TOOLS_BY_NAME), 4)


if __name__ == "__main__":
    unittest.main()

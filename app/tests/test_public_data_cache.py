"""TTL-кэш агрегата /data: один SQL на окно, ключ days, сброс и ошибки."""

from __future__ import annotations

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from auth.secrets import generate_key
from reports import public_data
from storage import db

DB_PATH = "/tmp/opencode/test-public-data-cache.sqlite3"

EXPECTED_KEYS = {
    "updated", "days", "max_day", "totals", "total", "week", "prev_week",
    "reliability", "top_actions", "max_action", "table", "max_total", "leader",
    "labels", "colors", "first_day", "weekly", "accounts", "errors_7d",
    "active_actions",
}


class PublicDataCacheTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old = {k: os.environ.get(k) for k in (
            "MAIS_MCP_DB_PATH", "MAIS_MCP_TOKEN_ENCRYPTION_KEY", "MAIS_MCP_SKIP_LEGACY",
            "MAIS_MCP_PROVIDER_BACKEND", "MAIS_MCP_PUBLIC_DATA_CACHE_TTL")}
        os.environ["MAIS_MCP_DB_PATH"] = DB_PATH
        os.environ["MAIS_MCP_TOKEN_ENCRYPTION_KEY"] = generate_key()
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        os.environ["MAIS_MCP_PROVIDER_BACKEND"] = "fixture"
        os.environ.pop("MAIS_MCP_PUBLIC_DATA_CACHE_TTL", None)
        for suffix in ("", "-wal", "-shm"):
            Path(DB_PATH + suffix).unlink(missing_ok=True)
        now = datetime.now(timezone.utc)

        def ts(minutes_ago: int) -> str:
            return (now - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")

        rows = [
            (ts(50), "direct.campaigns.list", "ok"),
            (ts(45), "metrica.reports.get", "ok"),
            (ts(40), "callibri.calls.list", "ok"),
        ]
        for at, action, outcome in rows:
            db.execute("INSERT INTO audit_events(at,event,owner,tool,action_id,mode,connection_id,outcome,input_sha256)"
                       " VALUES(?,?,?,?,?,?,?,?,?)",
                       (at, "mcp_request", "private.owner@example.com", "execute_action",
                        action, "read", "", outcome, ""))
        db.execute(
            "INSERT INTO connections(connection_id,source,owner,label,account_ref,site_id,"
            "token_ref,full_access) VALUES(?,?,?,?,?,?,?,?)",
            ("conn-cache", "metrica", "private.owner@example.com", "Metrica", "12345678",
             None, "secret-token-ref", 0),
        )

    @classmethod
    def tearDownClass(cls):
        public_data.clear_cache()
        for suffix in ("", "-wal", "-shm"):
            Path(DB_PATH + suffix).unlink(missing_ok=True)
        for key, value in cls.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def setUp(self):
        public_data.clear_cache()
        self._ttl = os.environ.pop("MAIS_MCP_PUBLIC_DATA_CACHE_TTL", None)

    def tearDown(self):
        public_data.clear_cache()
        if self._ttl is None:
            os.environ.pop("MAIS_MCP_PUBLIC_DATA_CACHE_TTL", None)
        else:
            os.environ["MAIS_MCP_PUBLIC_DATA_CACHE_TTL"] = self._ttl

    def test_second_call_within_ttl_does_not_query_db(self):
        with patch.object(db, "query", wraps=db.query) as spy:
            first = public_data.overview(7)
            second = public_data.overview(7)
        # Один расчёт = два запроса: audit_events + connections.
        self.assertEqual(spy.call_count, 2)
        self.assertEqual(first, second)

    def test_refetch_after_ttl(self):
        clock = [1000.0]
        with patch("reports.public_data.time.monotonic", side_effect=lambda: clock[0]):
            with patch.object(db, "query", wraps=db.query) as spy:
                public_data.overview(7)
                self.assertEqual(spy.call_count, 2)
                clock[0] += 44.0  # внутри окна 45 с
                public_data.overview(7)
                self.assertEqual(spy.call_count, 2)
                clock[0] += 2.0  # окно истекло
                public_data.overview(7)
                self.assertEqual(spy.call_count, 4)

    def test_custom_ttl_from_env(self):
        os.environ["MAIS_MCP_PUBLIC_DATA_CACHE_TTL"] = "5"
        clock = [2000.0]
        with patch("reports.public_data.time.monotonic", side_effect=lambda: clock[0]):
            with patch.object(db, "query", wraps=db.query) as spy:
                public_data.overview(7)
                clock[0] += 4.0
                public_data.overview(7)
                self.assertEqual(spy.call_count, 2)
                clock[0] += 2.0
                public_data.overview(7)
                self.assertEqual(spy.call_count, 4)

    def test_different_days_are_different_keys(self):
        with patch.object(db, "query", wraps=db.query) as spy:
            public_data.overview(7)
            public_data.overview(30)
            self.assertEqual(spy.call_count, 4)
            public_data.overview(7)
            public_data.overview(30)
            self.assertEqual(spy.call_count, 4)

    def test_clear_cache_forces_refetch(self):
        with patch.object(db, "query", wraps=db.query) as spy:
            public_data.overview(7)
            public_data.overview(7)
            self.assertEqual(spy.call_count, 2)
            public_data.clear_cache()
            public_data.overview(7)
            self.assertEqual(spy.call_count, 4)

    def test_db_error_is_not_cached(self):
        real = db.query
        calls: list[str] = []

        def flaky(sql, params=()):
            calls.append(sql)
            if len(calls) == 1:
                raise RuntimeError("db down")
            return real(sql, params)

        with patch.object(db, "query", side_effect=flaky):
            with self.assertRaises(RuntimeError):
                public_data.overview(7)
            data = public_data.overview(7)
            self.assertEqual(data["totals"]["direct"], 1)
            before = len(calls)
            public_data.overview(7)
            self.assertEqual(len(calls), before)

    def test_concurrent_first_calls_scan_once(self):
        import threading

        real = db.query
        counts = {"n": 0}
        counts_lock = threading.Lock()

        def counting(sql, params=()):
            with counts_lock:
                counts["n"] += 1
            return real(sql, params)

        errors: list[BaseException] = []

        def worker():
            try:
                public_data.overview(7)
            except BaseException as exc:  # pragma: no cover - диагностика
                errors.append(exc)

        with patch.object(db, "query", side_effect=counting):
            threads = [threading.Thread(target=worker) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=30)

        self.assertEqual(errors, [])
        # Параллельные холодные запросы коалесцируются в один расчёт.
        self.assertEqual(counts["n"], 2)

    def test_response_format_unchanged(self):
        data = public_data.overview(7)
        self.assertEqual(set(data), EXPECTED_KEYS)
        self.assertEqual(set(data["totals"]), set(public_data.SOURCE_LABELS))
        self.assertEqual(set(data["reliability"]), set(public_data.SOURCE_LABELS))
        for row in data["days"]:
            self.assertEqual(set(row), {"date", "total", "sources"})
            self.assertEqual(set(row["sources"]), set(public_data.SOURCE_LABELS))
        for row in data["weekly"]:
            self.assertEqual(set(row), {"week", "total", "sources"})
        for row in data["table"]:
            self.assertEqual(set(row), {"date", "total", "sources"})

    def test_no_pii_in_payload(self):
        dumped = json.dumps(public_data.overview(7), ensure_ascii=False)
        for needle in ("private.owner@example.com", "secret-token-ref", "12345678"):
            self.assertNotIn(needle, dumped)


if __name__ == "__main__":
    unittest.main()

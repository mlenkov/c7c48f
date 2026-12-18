"""A2: retention по TTL, dry-run, секреты Callibri, job и CLI.

Время полностью управляемое: `prune(now=...)` получает фиксированный момент,
поэтому тесты не зависят от системных часов и не спят.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import jobs
import retention
from storage import db
from tests.db_isolation import TemporaryDatabaseTest
from tests.test_jobs import FakeClock, FedEvent

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)
GROUPS = (
    "oauth_states",
    "oauth_codes",
    "pending_callibri",
    "knowledge_grants",
    "idempotency",
    "intents",
    "audit_events",
    "usage_events",
    "notifications",
    "agent_tokens",
)


def stamp(moment: datetime) -> str:
    return (
        moment.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def ago(*, days: int = 0, minutes: int = 0, moment: datetime = NOW) -> str:
    return stamp(moment - timedelta(days=days, minutes=minutes))


def ahead(*, days: int = 0, minutes: int = 0, moment: datetime = NOW) -> str:
    return stamp(moment + timedelta(days=days, minutes=minutes))


class RetentionTestCase(TemporaryDatabaseTest, unittest.TestCase):
    def setUp(self):
        super().setUp()
        # Legacy-файлы (runs/audit.jsonl) иначе импортируются в тестовую БД,
        # и счётчики строк зависят от состояния хоста.
        os.environ["MAIS_MCP_SKIP_LEGACY"] = "1"
        self.secrets = Path(tempfile.mkdtemp(prefix="retention-secrets-"))
        self.addCleanup(shutil.rmtree, self.secrets, ignore_errors=True)
        patcher = patch.object(retention, "SECRETS_DIR", self.secrets)
        patcher.start()
        self.addCleanup(patcher.stop)

    # ------------------------------------------------------------- фикстуры

    def oauth_state(self, state: str, created_at: str) -> None:
        db.execute(
            "INSERT INTO oauth_states(state,owner,source,integration_id,created_at)"
            " VALUES(?,?,?,?,?)",
            (state, "owner", "direct", "", created_at),
        )

    def pending(self, token_ref: str, created_at: str) -> None:
        db.execute(
            "INSERT INTO pending_callibri(token_ref,owner,email,label,sites,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (token_ref, "owner", "a@example.test", "Callibri", "[]", created_at),
        )

    def grant(self, action_id: str, expires_at: str) -> None:
        db.execute(
            "INSERT INTO knowledge_grants(owner,action_id,granted_at,expires_at)"
            " VALUES(?,?,?,?)",
            ("owner", action_id, ago(days=1), expires_at),
        )

    def intent(
        self,
        intent_id: str,
        status: str,
        *,
        created_at: str,
        updated_at: str,
    ) -> None:
        db.execute(
            "INSERT INTO intents(intent_id,owner,action_id,connection_id,status,plan,"
            "summary_hash,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (
                intent_id,
                "owner",
                "wordstat.regions.tree.get",
                None,
                status,
                "{}",
                "hash",
                created_at,
                updated_at,
            ),
        )

    def idempotency(self, key: str, intent_id: str) -> None:
        db.execute(
            "INSERT INTO idempotency(owner,action_id,idem_key,intent_id)"
            " VALUES(?,?,?,?)",
            ("owner", "wordstat.regions.tree.get", key, intent_id),
        )

    def audit(self, at: str) -> None:
        db.execute(
            "INSERT INTO audit_events(at,event,owner,tool,action_id,mode,"
            "connection_id,outcome,input_sha256) VALUES(?,?,?,?,?,?,?,?,?)",
            (at, "call", "owner", "search_actions", None, "read", None, "ok", "x"),
        )

    def usage(self, at: str) -> None:
        db.execute(
            "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,"
            "outcome,request_id) VALUES(?,?,?,?,?,?,?,?)",
            ("owner", at, "wordstat.regions.tree.get", "wordstat", 1, 0.0, "ok", "r"),
        )

    def notification(self, created_at: str, read_at: str | None) -> None:
        db.execute(
            "INSERT INTO notifications(owner,kind,title,body,created_at,read_at)"
            " VALUES(?,?,?,?,?,?)",
            ("owner", "limit_warning:80:daily", "Лимит", "", created_at, read_at),
        )

    def count(self, table: str) -> int:
        row = db.query_one(f"SELECT COUNT(*) AS n FROM {table}")
        return int(row["n"]) if row is not None else 0

    def seed_old_and_fresh(self, moment: datetime = NOW) -> None:
        self.oauth_state("old-state", ago(minutes=16, moment=moment))
        self.oauth_state("fresh-state", ago(minutes=1, moment=moment))
        db.execute(
            "INSERT INTO oauth_codes(code_hash,owner,created_at) VALUES(?,?,?)",
            ("old-code", "owner", ago(minutes=16, moment=moment)),
        )
        db.execute(
            "INSERT INTO oauth_codes(code_hash,owner,created_at) VALUES(?,?,?)",
            ("fresh-code", "owner", ago(minutes=1, moment=moment)),
        )
        self.pending("callibri-old", ago(minutes=61, moment=moment))
        self.pending("callibri-fresh", ago(minutes=1, moment=moment))
        self.grant("old.action", ago(minutes=1, moment=moment))
        self.grant("fresh.action", ahead(minutes=10, moment=moment))
        self.intent(
            "old-intent", "executed",
            created_at=ago(days=100, moment=moment),
            updated_at=ago(days=91, moment=moment),
        )
        self.intent(
            "fresh-intent", "executed",
            created_at=ago(days=1, moment=moment), updated_at=ago(days=1, moment=moment),
        )
        self.idempotency("old-key", "old-intent")
        self.idempotency("fresh-key", "fresh-intent")
        self.audit(ago(days=181, moment=moment))
        self.audit(ago(days=1, moment=moment))
        self.usage(ago(days=401, moment=moment))
        self.usage(ago(days=1, moment=moment))
        self.notification(ago(days=100, moment=moment), ago(days=100, moment=moment))
        self.notification(ago(days=1, moment=moment), ago(days=1, moment=moment))
        db.execute(
            "INSERT INTO agent_tokens(token_id,owner,name,prefix,token_hash,created_at,expires_at,revoked_at,scope)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            ("old-token", "owner", "old", "p", "hold", ago(days=120, moment=moment), ago(days=100, moment=moment), None, "read_only"),
        )
        db.execute(
            "INSERT INTO agent_tokens(token_id,owner,name,prefix,token_hash,created_at,expires_at,revoked_at,scope)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            ("fresh-token", "owner", "fresh", "p", "hfresh", ago(days=1, moment=moment), ahead(days=10, moment=moment), None, "read_only"),
        )

    # ------------------------------------------------------------------ TTL

    def test_prune_deletes_each_group_by_ttl_and_keeps_fresh_rows(self):
        self.seed_old_and_fresh()

        counts = retention.prune(now=NOW)

        self.assertEqual(counts, {key: 1 for key in GROUPS})
        for table in GROUPS:
            with self.subTest(table=table):
                self.assertEqual(self.count(table), 1)
        # Старые строки удалены, свежие остались.
        self.assertIsNone(db.query_one("SELECT 1 FROM oauth_states WHERE state='old-state'"))
        self.assertIsNotNone(db.query_one("SELECT 1 FROM oauth_states WHERE state='fresh-state'"))
        self.assertIsNone(db.query_one("SELECT 1 FROM intents WHERE intent_id='old-intent'"))
        self.assertIsNotNone(db.query_one("SELECT 1 FROM intents WHERE intent_id='fresh-intent'"))
        self.assertIsNone(db.query_one("SELECT 1 FROM idempotency WHERE idem_key='old-key'"))
        self.assertIsNotNone(db.query_one("SELECT 1 FROM idempotency WHERE idem_key='fresh-key'"))

    def test_dry_run_reports_counts_without_changing_db(self):
        self.seed_old_and_fresh()
        before = {table: self.count(table) for table in GROUPS}

        counts = retention.prune(now=NOW, dry_run=True)

        self.assertEqual(counts, {key: 1 for key in GROUPS})
        self.assertEqual({table: self.count(table) for table in GROUPS}, before)

    def test_repeated_prune_is_idempotent(self):
        self.seed_old_and_fresh()
        self.assertEqual(retention.prune(now=NOW), {key: 1 for key in GROUPS})

        after_first = {table: self.count(table) for table in GROUPS}
        self.assertEqual(
            retention.prune(now=NOW),
            {key: 0 for key in GROUPS},
        )
        self.assertEqual({table: self.count(table) for table in GROUPS}, after_first)

    def test_ttl_override_from_environment(self):
        self.oauth_state("state-20-minutes", ago(minutes=20))

        with patch.dict(
            os.environ, {"MAIS_MCP_RETENTION_OAUTH_STATES_MINUTES": "30"}
        ):
            counts = retention.prune(now=NOW, dry_run=True)

        self.assertEqual(counts["oauth_states"], 0)
        self.assertIsNotNone(
            db.query_one("SELECT 1 FROM oauth_states WHERE state='state-20-minutes'")
        )

    # -------------------------------------------------------------- секреты

    def test_pending_secret_removed_only_with_its_row(self):
        old_path = self.secrets / "callibri-old.enc"
        fresh_path = self.secrets / "callibri-fresh.enc"
        old_path.write_text("old", encoding="utf-8")
        fresh_path.write_text("fresh", encoding="utf-8")
        self.pending("callibri-old", ago(minutes=61))
        self.pending("callibri-fresh", ago(minutes=1))

        counts = retention.prune(now=NOW)

        self.assertEqual(counts["pending_callibri"], 1)
        self.assertFalse(old_path.exists())
        self.assertTrue(fresh_path.exists())
        self.assertIsNone(
            db.query_one("SELECT 1 FROM pending_callibri WHERE token_ref='callibri-old'")
        )
        self.assertIsNotNone(
            db.query_one("SELECT 1 FROM pending_callibri WHERE token_ref='callibri-fresh'")
        )

    def test_dry_run_keeps_pending_secret(self):
        path = self.secrets / "callibri-dry.enc"
        path.write_text("secret", encoding="utf-8")
        self.pending("callibri-dry", ago(minutes=61))

        counts = retention.prune(now=NOW, dry_run=True)

        self.assertEqual(counts["pending_callibri"], 1)
        self.assertTrue(path.exists())
        self.assertEqual(self.count("pending_callibri"), 1)

    def test_missing_pending_secret_file_is_not_an_error(self):
        self.pending("callibri-no-file", ago(minutes=61))

        counts = retention.prune(now=NOW)

        self.assertEqual(counts["pending_callibri"], 1)
        self.assertEqual(self.count("pending_callibri"), 0)

    def test_secret_path_cannot_escape_secrets_dir(self):
        outside = self.secrets.parent / "escape.enc"
        outside.write_text("outside", encoding="utf-8")
        self.pending("../escape", ago(minutes=61))

        counts = retention.prune(now=NOW)

        self.assertEqual(counts["pending_callibri"], 1)
        self.assertTrue(outside.exists())
        outside.unlink()

    # ------------------------------------------------------- активные intent

    def test_prepared_and_confirmed_intents_are_never_pruned(self):
        self.intent(
            "old-prepared", "prepared",
            created_at=ago(days=400), updated_at=ago(days=400),
        )
        self.intent(
            "old-confirmed", "confirmed",
            created_at=ago(days=400), updated_at=ago(days=399),
        )

        counts = retention.prune(now=NOW)

        self.assertEqual(counts["intents"], 0)
        self.assertIsNotNone(
            db.query_one("SELECT 1 FROM intents WHERE intent_id='old-prepared'")
        )
        self.assertIsNotNone(
            db.query_one("SELECT 1 FROM intents WHERE intent_id='old-confirmed'")
        )

    def test_usage_rollups_are_never_pruned(self):
        db.execute(
            "INSERT INTO usage_rollups(owner,window,bucket,units,calls,cost_rub)"
            " VALUES(?,?,?,?,?,?)",
            ("owner", "daily", "2025-01-01", 10, 2, 0.0),
        )
        self.usage(ago(days=401))

        counts = retention.prune(now=NOW)

        self.assertEqual(counts["usage_events"], 1)
        self.assertEqual(self.count("usage_rollups"), 1)

    # --------------------------------------------------------------- job/CLI

    def test_start_job_does_not_start_when_flag_is_off(self):
        with patch.dict(os.environ, {jobs.JOBS_FLAG: "false"}):
            job = retention.start_retention_job()

        self.assertIsNotNone(job)
        self.assertFalse(job.is_alive())
        self.assertIsNone(job.thread)
        self.assertEqual(job.stats(), {"runs": 0, "skipped": 0, "errors": 0})

    def test_enabled_job_runs_prune_on_short_interval(self):
        clock = FakeClock()
        event = FedEvent(clock, budget=1)
        calls: list[int] = []

        def fake_prune():
            calls.append(1)
            return {key: 0 for key in GROUPS}

        with patch.dict(os.environ, {jobs.JOBS_FLAG: "true"}):
            with patch.object(retention, "prune", side_effect=fake_prune):
                job = retention.start_retention_job(
                    interval_hours=1.0,
                    clock=clock,
                    stop_event=event,
                )
                self.assertIsNotNone(job)
                self.assertTrue(job.join(timeout=2.0))

        self.assertEqual(len(calls), 1)
        self.assertEqual(job.stats()["runs"], 1)
        self.assertEqual(job.stats()["errors"], 0)

    def test_cli_dry_run_prints_counts_and_does_not_write(self):
        # CLI не принимает момент времени: сеем относительно реальных часов,
        # иначе «свежая» строка может оказаться старше TTL к моменту запуска.
        self.seed_old_and_fresh(moment=datetime.now(timezone.utc))
        before = {table: self.count(table) for table in GROUPS}

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = retention.main(["--dry-run", "--json"])

        self.assertEqual(code, 0)
        self.assertEqual(json.loads(buffer.getvalue()), {key: 1 for key in GROUPS})
        self.assertEqual({table: self.count(table) for table in GROUPS}, before)

    # ------------------------------------------------------ T-1.2-retention-full

    def test_oauth_codes_pruned_by_ttl(self):
        old = ago(minutes=16)
        fresh = ago(minutes=1)
        db.execute(
            "INSERT INTO oauth_codes(code_hash,owner,created_at) VALUES(?,?,?)",
            ("old-code", "owner", old),
        )
        db.execute(
            "INSERT INTO oauth_codes(code_hash,owner,created_at) VALUES(?,?,?)",
            ("fresh-code", "owner", fresh),
        )

        counts = retention.prune(now=NOW)

        self.assertEqual(counts["oauth_codes"], 1)
        self.assertIsNone(db.query_one("SELECT 1 FROM oauth_codes WHERE code_hash='old-code'"))
        self.assertIsNotNone(db.query_one("SELECT 1 FROM oauth_codes WHERE code_hash='fresh-code'"))

    def test_agent_tokens_revoked_and_expired_pruned(self):
        db.execute(
            "INSERT INTO agent_tokens(token_id,owner,name,prefix,token_hash,created_at,expires_at,revoked_at,scope)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            ("old-revoked", "owner", "r", "p", "h1", ago(days=120), ahead(days=10), ago(days=100), "read_only"),
        )
        db.execute(
            "INSERT INTO agent_tokens(token_id,owner,name,prefix,token_hash,created_at,expires_at,revoked_at,scope)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            ("old-expired", "owner", "e", "p", "h2", ago(days=120), ago(days=100), None, "read_only"),
        )
        db.execute(
            "INSERT INTO agent_tokens(token_id,owner,name,prefix,token_hash,created_at,expires_at,revoked_at,scope)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            ("active", "owner", "a", "p", "h3", ago(days=1), ahead(days=10), None, "read_only"),
        )
        db.execute(
            "INSERT INTO agent_tokens(token_id,owner,name,prefix,token_hash,created_at,expires_at,revoked_at,scope)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            ("fresh-revoked", "owner", "fr", "p", "h4", ago(days=10), ahead(days=10), ago(days=1), "read_only"),
        )

        counts = retention.prune(now=NOW)

        self.assertEqual(counts["agent_tokens"], 2)
        self.assertIsNone(db.query_one("SELECT 1 FROM agent_tokens WHERE token_id='old-revoked'"))
        self.assertIsNone(db.query_one("SELECT 1 FROM agent_tokens WHERE token_id='old-expired'"))
        self.assertIsNotNone(db.query_one("SELECT 1 FROM agent_tokens WHERE token_id='active'"))
        self.assertIsNotNone(db.query_one("SELECT 1 FROM agent_tokens WHERE token_id='fresh-revoked'"))


if __name__ == "__main__":
    unittest.main()

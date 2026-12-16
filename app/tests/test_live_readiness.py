"""Матрица готовности live-доступа: состояния выводятся без догадок."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from reports.live_readiness import status, summarize


def _iso(delta: timedelta) -> str:
    moment = datetime.now(timezone.utc) - delta
    return moment.replace(microsecond=0).isoformat().replace("+00:00", "Z")


class StatusTest(unittest.TestCase):
    def test_status_blocked_when_no_credential(self):
        row = status(
            "direct",
            credential="",
            last_ok=None,
            last_error=None,
            blocker="Direct API application not approved",
        )
        self.assertEqual(row["state"], "blocked")
        self.assertIn("application", row["blocker"])

    def test_no_credential_is_never_live_even_after_success(self):
        row = status(
            "metrica",
            credential="",
            last_ok=_iso(timedelta(minutes=5)),
            last_error=None,
            blocker="OAuth token revoked",
        )
        self.assertEqual(row["state"], "blocked")
        self.assertEqual(row["credential"], "")

    def test_recent_success_is_live(self):
        row = status(
            "metrica",
            credential="oauth",
            last_ok=_iso(timedelta(hours=1)),
            last_error=None,
            blocker="",
        )
        self.assertEqual(row["state"], "live")

    def test_stale_success_is_not_live(self):
        row = status(
            "metrica",
            credential="oauth",
            last_ok="2020-01-01T00:00:00Z",
            last_error=None,
            blocker="",
        )
        self.assertEqual(row["state"], "blocked")
        self.assertIn("24", row["blocker"])

    def test_error_after_success_is_degraded(self):
        row = status(
            "direct",
            credential="oauth",
            last_ok=_iso(timedelta(hours=2)),
            last_error=_iso(timedelta(minutes=10)),
            blocker="",
        )
        self.assertEqual(row["state"], "degraded")

    def test_error_without_success_is_blocked(self):
        row = status(
            "direct",
            credential="oauth",
            last_ok=None,
            last_error=_iso(timedelta(minutes=10)),
            blocker="",
        )
        self.assertEqual(row["state"], "blocked")
        self.assertIn("no successful call", row["blocker"])

    def test_error_before_recent_success_is_live(self):
        row = status(
            "direct",
            credential="oauth",
            last_ok=_iso(timedelta(minutes=10)),
            last_error=_iso(timedelta(hours=2)),
            blocker="",
        )
        self.assertEqual(row["state"], "live")

    def test_credential_without_observation_is_blocked(self):
        row = status(
            "wordstat",
            credential="cloud-api-key",
            last_ok=None,
            last_error=None,
            blocker="",
        )
        self.assertEqual(row["state"], "blocked")
        self.assertIn("not verified", row["blocker"])

    def test_fixture_credential_is_demo(self):
        row = status(
            "direct",
            credential="fixture",
            last_ok=None,
            last_error=None,
            blocker="",
        )
        self.assertEqual(row["state"], "demo")

    def test_row_carries_evidence(self):
        row = status(
            "callibri",
            credential="user-token",
            last_ok=_iso(timedelta(minutes=1)),
            last_error=None,
            blocker="",
        )
        evidence = row["evidence"]
        self.assertEqual(evidence["source"], "local://reports/live_readiness")
        self.assertIn("locator", evidence)
        self.assertIn("retrieved_at", evidence)


class SummarizeTest(unittest.TestCase):
    def test_summarize_counts_states(self):
        rows = [
            status("direct", credential="", last_ok=None, last_error=None, blocker="x"),
            status(
                "metrica",
                credential="oauth",
                last_ok=_iso(timedelta(hours=1)),
                last_error=None,
                blocker="",
            ),
        ]
        out = summarize(rows)
        self.assertEqual(out["blocked"], 1)
        self.assertEqual(out["live"], 1)
        self.assertEqual(out["rows"], rows)

    def test_summarize_counts_all_four_buckets(self):
        rows = [
            status("direct", credential="fixture", last_ok=None, last_error=None, blocker=""),
            status("metrica", credential="oauth", last_ok=_iso(timedelta(hours=1)),
                   last_error=None, blocker=""),
            status("wordstat", credential="cloud-api-key", last_ok=_iso(timedelta(hours=2)),
                   last_error=_iso(timedelta(minutes=5)), blocker=""),
            status("callibri", credential="", last_ok=None, last_error=None, blocker="no token"),
        ]
        out = summarize(rows)
        self.assertEqual(
            {key: out[key] for key in ("live", "degraded", "blocked", "demo")},
            {"live": 1, "degraded": 1, "blocked": 1, "demo": 1},
        )


if __name__ == "__main__":
    unittest.main()

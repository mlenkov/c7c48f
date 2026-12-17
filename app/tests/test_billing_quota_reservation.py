"""T-1.3: атомарное резервирование квоты/units/cost.

Красные на origin/main (нет reserve_usage/compensate_usage и есть TOCTOU),
зелёные на ветке с резервированием.
"""

from __future__ import annotations

import threading
import unittest
from datetime import datetime, timezone

from billing import service as billing_service
from storage import db
from tests.db_isolation import TemporaryDatabaseTest


NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)
OWNER = "quota-reserve-owner"
WINDOW = "daily"
BUCKET = "2026-12-17"


def _rollup_units(owner: str = OWNER, window: str = WINDOW, bucket: str = BUCKET) -> int:
    row = db.query_one(
        "SELECT units FROM usage_rollups WHERE owner=? AND window=? AND bucket=?",
        (owner, window, bucket),
    )
    return int(row["units"] or 0) if row is not None else 0


def _events_units_sum(owner: str = OWNER) -> int:
    row = db.query_one(
        "SELECT COALESCE(SUM(units), 0) AS n FROM usage_events WHERE owner=?",
        (owner,),
    )
    return int(row["n"] or 0)


def _insert_event(owner: str, units: int, outcome: str = "ok") -> None:
    db.execute(
        "INSERT INTO usage_events(owner,at,action_id,source,units,cost_rub,outcome,request_id)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (owner, "2026-12-17T12:00:00Z", "test.action", "test", units, 0.0, outcome, None),
    )


class QuotaReservationTest(TemporaryDatabaseTest, unittest.TestCase):
    def test_parallel_reserve_one_slot_allows_single_winner(self):
        """N параллельных резервов при остатке 1 => ровно 1 успех."""
        # лимит 1, остаток 1
        results = []
        errors = []
        lock = threading.Lock()
        start = threading.Barrier(8)

        def worker():
            try:
                start.wait(timeout=5)
                r = billing_service.reserve_usage(
                    OWNER, source="test", units=1,
                    window=WINDOW, bucket=BUCKET, limit=1, now=NOW,
                )
                with lock:
                    results.append(r)
            except Exception as exc:  # noqa: BLE001
                with lock:
                    errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        self.assertEqual(errors, [])
        allowed = [r for r in results if r.get("allowed")]
        denied = [r for r in results if not r.get("allowed")]
        self.assertEqual(len(allowed), 1, results)
        self.assertEqual(len(denied), 7, results)
        self.assertEqual(_rollup_units(), 1)

    def test_rollup_equals_sum_of_events_after_success_and_failure(self):
        """rollup сходится к сумме usage_events (успех + compensated failure)."""
        # успех: reserve + finalize(event units=1)
        ok = billing_service.reserve_usage(
            OWNER, source="test", units=1,
            window=WINDOW, bucket=BUCKET, limit=10, now=NOW,
        )
        self.assertTrue(ok.get("allowed"))
        _insert_event(OWNER, 1, "ok")

        # неуспех: reserve + compensate + event units=0
        fail = billing_service.reserve_usage(
            OWNER, source="test", units=2,
            window=WINDOW, bucket=BUCKET, limit=10, now=NOW,
        )
        self.assertTrue(fail.get("allowed"))
        billing_service.compensate_usage(fail.get("reservation"))
        _insert_event(OWNER, 0, "error")

        self.assertEqual(_rollup_units(), _events_units_sum())
        self.assertEqual(_rollup_units(), 1)

    def test_crash_between_reserve_and_record_compensates_deterministically(self):
        """Краш между reserve и record => компенсация возвращает инвариант."""
        before = _rollup_units()
        reserved = billing_service.reserve_usage(
            OWNER, source="test", units=3,
            window=WINDOW, bucket=BUCKET, limit=10, now=NOW,
        )
        self.assertTrue(reserved.get("allowed"))
        self.assertEqual(_rollup_units(), before + 3)

        # "краш": событие не записано. Компенсация детерминирована.
        comp = billing_service.compensate_usage(reserved.get("reservation"))
        self.assertEqual(comp.get("compensated"), 1)
        # компенсированный вызов фиксируем как событие с units=0
        _insert_event(OWNER, 0, "error")

        self.assertEqual(_rollup_units(), before)
        self.assertEqual(_rollup_units(), _events_units_sum())


if __name__ == "__main__":
    unittest.main()

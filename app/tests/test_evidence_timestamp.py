"""D1: evidence.retrieved_at must reflect call time, not module import time."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from mais_mcp import evidence


class EvidenceTimestampTest(unittest.TestCase):
    def test_make_uses_call_time_not_frozen_constant(self):
        t1 = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 1, 1, 10, 0, 5, tzinfo=timezone.utc)
        with patch("mais_mcp.evidence.datetime") as dt:
            dt.now.side_effect = [t1, t2]
            dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            a = evidence.make("local://x", "loc:a")
            b = evidence.make("local://x", "loc:b")
        self.assertEqual(a["retrieved_at"], "2026-01-01T10:00:00Z")
        self.assertEqual(b["retrieved_at"], "2026-01-01T10:00:05Z")
        self.assertNotEqual(a["retrieved_at"], b["retrieved_at"])

    def test_explicit_retrieved_at_is_respected(self):
        explicit = "2030-12-31T23:59:59Z"
        out = evidence.make("local://x", "loc:explicit", retrieved_at=explicit)
        self.assertEqual(out["retrieved_at"], explicit)

    def test_local_fixture_uses_call_time(self):
        t = datetime(2026, 6, 1, 12, 30, 0, tzinfo=timezone.utc)
        with patch("mais_mcp.evidence.datetime") as dt:
            dt.now.return_value = t
            dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            out = evidence.local_fixture("loc:fixture")
        self.assertEqual(out["retrieved_at"], "2026-06-01T12:30:00Z")


if __name__ == "__main__":
    unittest.main()

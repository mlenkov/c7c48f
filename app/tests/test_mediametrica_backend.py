import unittest

from integrations.plugins.mediametrica.backend import MediaMetricaBackend
from providers.yandex.common import ProviderError


class MediaMetricaBackendValidationTest(unittest.TestCase):
    def setUp(self):
        self.backend = MediaMetricaBackend(token="test-token")

    def test_campaigns_list_rejects_bad_limit(self):
        with self.assertRaises(ProviderError) as ctx:
            self.backend.campaigns_list({"limit": 0})
        self.assertEqual(ctx.exception.code, "invalid_input")
        self.assertEqual((ctx.exception.details or {}).get("field"), "limit")

    def test_campaign_get_requires_campaign_id(self):
        with self.assertRaises(ProviderError) as ctx:
            self.backend.campaign_get({})
        self.assertEqual(ctx.exception.code, "invalid_input")
        self.assertEqual((ctx.exception.details or {}).get("field"), "campaign_id")

    def test_report_get_requires_dates(self):
        with self.assertRaises(ProviderError) as ctx:
            self.backend.report_get({"date_to": "2026-01-01"})
        self.assertEqual(ctx.exception.code, "invalid_input")
        self.assertEqual((ctx.exception.details or {}).get("field"), "date_from")

    def test_report_get_rejects_invalid_period(self):
        with self.assertRaises(ProviderError) as ctx:
            self.backend.report_get({"date_from": "2026-02-01", "date_to": "2026-01-01"})
        self.assertEqual(ctx.exception.code, "invalid_input")

    def test_unknown_action_raises_key_error(self):
        with self.assertRaises(KeyError):
            self.backend.read("mediametrica.unknown", {})


if __name__ == "__main__":
    unittest.main()

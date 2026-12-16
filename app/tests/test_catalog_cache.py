"""Каталог действий читается с диска один раз."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from catalog import loader


class ActionsCacheTest(unittest.TestCase):
    def setUp(self):
        loader.reset_cache()

    def tearDown(self):
        loader.reset_cache()

    def test_disk_is_read_once(self):
        with patch.object(loader, "_load_from_disk",
                          wraps=loader._load_from_disk) as spy:
            first = loader.load_actions()
            second = loader.load_actions()
        self.assertEqual(spy.call_count, 1)
        self.assertIs(first, second)

    def test_reset_forces_a_reload(self):
        loader.load_actions()
        with patch.object(loader, "_load_from_disk",
                          wraps=loader._load_from_disk) as spy:
            loader.reset_cache()
            loader.load_actions()
        self.assertEqual(spy.call_count, 1)


if __name__ == "__main__":
    unittest.main()

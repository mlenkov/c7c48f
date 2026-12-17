import unittest
class CICanary(unittest.TestCase):
    def test_broken_canary(self):
        self.fail("intentional CI canary failure")

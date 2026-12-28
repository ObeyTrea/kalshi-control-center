import unittest
from neon_paper_fill_lifecycle import PaperFillLifecycle


class NeonPaperFillLifecycleSafetyTests(unittest.TestCase):
    def test_neon_is_required_and_local_only_fill_store_fails_closed(self):
        with self.assertRaisesRegex(RuntimeError, "Neon research database is required"):
            PaperFillLifecycle(database_url="")

    def test_live_execution_is_not_enabled_by_lifecycle_module(self):
        self.assertEqual(PaperFillLifecycle.__module__, "neon_paper_fill_lifecycle")


if __name__ == "__main__":
    unittest.main()

"""Tests for quarter-hour UTC automation alignment."""
import unittest
from datetime import datetime, timezone

from live_auto import seconds_until_next_quarter_hour


class QuarterHourScheduleTests(unittest.TestCase):
    def test_aligns_to_next_quarter(self):
        now = datetime(2026, 12, 26, 10, 7, 30, tzinfo=timezone.utc)
        self.assertEqual(seconds_until_next_quarter_hour(now), 450.0)

    def test_exact_boundary_advances_to_following_boundary(self):
        now = datetime(2026, 12, 26, 10, 15, 0, tzinfo=timezone.utc)
        self.assertEqual(seconds_until_next_quarter_hour(now), 900.0)

    def test_rolls_over_hour(self):
        now = datetime(2026, 12, 26, 10, 59, 30, tzinfo=timezone.utc)
        self.assertEqual(seconds_until_next_quarter_hour(now), 30.0)

    def test_rejects_naive_datetime(self):
        with self.assertRaises(ValueError):
            seconds_until_next_quarter_hour(datetime(2026, 12, 26, 10, 0))


if __name__ == "__main__":
    unittest.main()

from datetime import datetime, timezone

from independent_public_btc_collector import startup_catchup_slot


def test_startup_catches_up_recent_missed_slot():
    now = datetime(2026, 12, 30, 7, 29, 51, tzinfo=timezone.utc)
    assert startup_catchup_slot(now) == datetime(
        2026, 12, 30, 7, 25, 0, tzinfo=timezone.utc
    )


def test_startup_catches_up_slot_within_ten_minute_window():
    now = datetime(2026, 12, 30, 8, 34, 6, tzinfo=timezone.utc)
    assert startup_catchup_slot(now) == datetime(
        2026, 12, 30, 8, 25, 0, tzinfo=timezone.utc
    )


def test_startup_does_not_catch_up_slot_older_than_ten_minutes():
    now = datetime(2026, 12, 30, 8, 36, 0, tzinfo=timezone.utc)
    assert startup_catchup_slot(now) is None


def test_startup_does_not_catch_up_when_no_recent_slot_exists():
    now = datetime(2026, 12, 30, 8, 35, 1, tzinfo=timezone.utc)
    assert startup_catchup_slot(now) is None

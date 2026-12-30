from datetime import datetime, timezone
import unittest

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


class _FakeCursor:
    def __init__(self):
        self.queries = []
        self._fetch = None

    def execute(self, query, params=None):
        self.queries.append((query, params))
        if "SELECT EXISTS" in query:
            self._fetch = (True,)

    def fetchone(self):
        return self._fetch


class _FakeConnection:
    def __init__(self):
        self.cursor_instance = _FakeCursor()
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.committed = True


def test_persistence_guard_skips_duplicate_slot_under_advisory_lock():
    from datetime import datetime, timezone
    from uuid import uuid4

    from independent_public_btc_collector import _persist_and_verify

    connection = _FakeConnection()

    def connect(_url):
        return connection

    slot = datetime(2026, 12, 30, 8, 25, tzinfo=timezone.utc)
    result = _persist_and_verify(
        uuid4(),
        slot,
        datetime(2026, 12, 30, 8, 34, tzinfo=timezone.utc),
        database_url="postgresql://test",
        connect=connect,
    )

    assert result["status"] == "DUPLICATE_SLOT"
    assert result["duplicate_slot"] is True
    assert result["database_write_verified"] is False
    queries = [query for query, _ in connection.cursor_instance.queries]
    assert any("pg_advisory_xact_lock" in query for query in queries)
    assert any("SELECT EXISTS" in query for query in queries)
    assert not any(query.lstrip().startswith("INSERT") for query in queries)


class CollectionRecoveryDecisionTests(unittest.TestCase):
    def test_recovers_current_slot_when_last_success_is_stale(self):
        from independent_public_btc_collector import collection_recovery_decision
        now = datetime(2026, 12, 30, 7, 25, 30, tzinfo=timezone.utc)
        last = datetime(2026, 12, 30, 7, 10, 0, tzinfo=timezone.utc)
        result = collection_recovery_decision(now, last)
        self.assertEqual(result["status"], "RECOVERY_REQUIRED")
        self.assertEqual(result["scheduled_for_utc"], "2026-12-30T07:25:00+00:00")

    def test_skips_when_recent_success_is_present(self):
        from independent_public_btc_collector import collection_recovery_decision
        now = datetime(2026, 12, 30, 7, 29, 0, tzinfo=timezone.utc)
        last = datetime(2026, 12, 30, 7, 25, 0, tzinfo=timezone.utc)
        self.assertEqual(
            collection_recovery_decision(now, last)["status"],
            "SKIPPED_RECENT_COLLECTION",
        )

    def test_does_not_replay_old_missed_slot(self):
        from independent_public_btc_collector import collection_recovery_decision
        now = datetime(2026, 12, 30, 7, 36, 0, tzinfo=timezone.utc)
        last = datetime(2026, 12, 30, 7, 10, 0, tzinfo=timezone.utc)
        self.assertEqual(
            collection_recovery_decision(now, last)["status"],
            "SKIPPED_OUTSIDE_SLOT_WINDOW",
        )

    def test_does_not_backfill_when_no_prior_success_and_slot_is_old(self):
        from independent_public_btc_collector import collection_recovery_decision
        now = datetime(2026, 12, 30, 7, 36, 0, tzinfo=timezone.utc)
        self.assertEqual(
            collection_recovery_decision(now, None)["status"],
            "SKIPPED_OUTSIDE_SLOT_WINDOW",
        )

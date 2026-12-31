# Criterion (AC#11): data persists after restart; open incident stays open,
# no second one. Monitors, checks and incidents survive reopening the same
# database file, and an open incident is not duplicated.

import pytest

from pulseboard.db import Database


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "pulseboard.db")


def _fail(db, monitor_id, at):
    return db.record_check(
        monitor_id, ok=False, status_code=500, duration_ms=12, error="boom", at=at
    )


def test_persistence_monitor_survives_reopen(db_path):
    db = Database(db_path)
    monitor = db.create_monitor(name="site", url="http://example.com")
    monitor_id = monitor["id"]
    db.close()

    db2 = Database(db_path)
    ids = [m["id"] for m in db2.list_monitors()]
    assert monitor_id in ids
    db2.close()


def test_persistence_check_survives_reopen(db_path):
    db = Database(db_path)
    monitor = db.create_monitor(name="site", url="http://example.com")
    monitor_id = monitor["id"]
    db.record_check(
        monitor_id, ok=True, status_code=200, duration_ms=12, error=None,
        at="2026-01-01T00:00:00Z",
    )
    before = len(db.list_checks(monitor_id))
    db.close()

    db2 = Database(db_path)
    after = len(db2.list_checks(monitor_id))
    assert before == 1
    assert after == 1
    db2.close()


def test_persistence_open_incident_stays_open_and_not_duplicated(db_path):
    db = Database(db_path)
    monitor = db.create_monitor(name="site", url="http://example.com")
    monitor_id = monitor["id"]
    _fail(db, monitor_id, "2026-01-01T00:00:00Z")
    _fail(db, monitor_id, "2026-01-01T00:01:00Z")
    assert len(db.list_incidents(open_only=True)) == 1
    db.close()

    db2 = Database(db_path)
    open_incidents = db2.list_incidents(open_only=True)
    assert len(open_incidents) == 1
    assert open_incidents[0]["ended_at"] is None

    # Failing again after restart must not create a second incident.
    _fail(db2, monitor_id, "2026-01-01T00:02:00Z")
    assert len(db2.list_incidents()) == 1
    assert len(db2.list_incidents(open_only=True)) == 1
    db2.close()

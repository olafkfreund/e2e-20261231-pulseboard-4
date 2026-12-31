# AC#7: When a monitor becomes `down`, one incident opens, and `started_at` is the
# time of the first of the two failed checks. The next ok check ends it. A monitor
# never has more than one open incident.
# Target: pulseboard/db.py::Database.record_check
import pytest

from pulseboard.db import Database


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "test.db"))
    yield database
    database.close()


def _incidents(db, monitor_id):
    return [i for i in db.list_incidents() if i["monitor_id"] == monitor_id]


def _check(db, monitor_id, ok, at):
    return db.record_check(
        monitor_id,
        ok=ok,
        status_code=200 if ok else 500,
        duration_ms=10,
        error=None if ok else "boom",
        at=at,
    )


@pytest.fixture
def monitor_id(db):
    return db.create_monitor(name="m", url="http://example.test", interval_seconds=60)["id"]


def test_record_check_two_failures_open_incident_with_started_at_of_first_failed_check(db, monitor_id):
    _check(db, monitor_id, True, "2024-01-01T00:00:00Z")
    _check(db, monitor_id, False, "2024-01-01T00:01:00Z")
    _check(db, monitor_id, False, "2024-01-01T00:02:00Z")
    incidents = _incidents(db, monitor_id)
    assert len(incidents) == 1
    assert incidents[0]["started_at"] == "2024-01-01T00:01:00Z"
    assert incidents[0]["ended_at"] is None


def test_record_check_consecutive_failures_keep_single_open_incident(db, monitor_id):
    _check(db, monitor_id, False, "2024-01-01T00:01:00Z")
    _check(db, monitor_id, False, "2024-01-01T00:02:00Z")
    _check(db, monitor_id, False, "2024-01-01T00:03:00Z")
    incidents = _incidents(db, monitor_id)
    open_incidents = [i for i in incidents if i["ended_at"] is None]
    assert len(incidents) == 1
    assert len(open_incidents) == 1
    assert incidents[0]["started_at"] == "2024-01-01T00:01:00Z"


def test_record_check_next_ok_ends_incident(db, monitor_id):
    _check(db, monitor_id, False, "2024-01-01T00:01:00Z")
    _check(db, monitor_id, False, "2024-01-01T00:02:00Z")
    _check(db, monitor_id, True, "2024-01-01T00:03:00Z")
    incidents = _incidents(db, monitor_id)
    assert len(incidents) == 1
    assert incidents[0]["started_at"] == "2024-01-01T00:01:00Z"
    assert incidents[0]["ended_at"] == "2024-01-01T00:03:00Z"


def test_record_check_failures_after_recovery_open_new_incident(db, monitor_id):
    _check(db, monitor_id, False, "2024-01-01T00:01:00Z")
    _check(db, monitor_id, False, "2024-01-01T00:02:00Z")
    _check(db, monitor_id, True, "2024-01-01T00:03:00Z")
    _check(db, monitor_id, False, "2024-01-01T00:04:00Z")
    _check(db, monitor_id, False, "2024-01-01T00:05:00Z")
    incidents = _incidents(db, monitor_id)
    open_incidents = [i for i in incidents if i["ended_at"] is None]
    assert len(incidents) == 2
    assert len(open_incidents) == 1
    assert open_incidents[0]["started_at"] == "2024-01-01T00:04:00Z"


def test_record_check_only_ok_checks_creates_no_incident(db, monitor_id):
    _check(db, monitor_id, True, "2024-01-01T00:00:00Z")
    _check(db, monitor_id, True, "2024-01-01T00:01:00Z")
    assert _incidents(db, monitor_id) == []

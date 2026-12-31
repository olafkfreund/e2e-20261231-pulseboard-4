# Criterion (AC#3): DELETE also removes checks and incidents of the monitor.
# Verify Database.delete_monitor removes the monitor's checks and incidents.

import pytest

from pulseboard.db import Database


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "pulseboard.db"))
    yield database
    database.close()


def _fail_twice(db, monitor_id):
    """Two failed checks in a row open an incident."""
    for _ in range(2):
        db.record_check(
            monitor_id, ok=False, status_code=500, duration_ms=20, error="boom"
        )


def _incidents_of(db, monitor_id):
    return [i for i in db.list_incidents() if i["monitor_id"] == monitor_id]


def test_delete_monitor_removes_monitor_checks_and_incidents(db):
    monitor = db.create_monitor(name="to-delete", url="http://example.com")
    monitor_id = monitor["id"]

    db.record_check(monitor_id, ok=True, status_code=200, duration_ms=10, error=None)
    _fail_twice(db, monitor_id)
    assert len(_incidents_of(db, monitor_id)) == 1

    assert db.delete_monitor(monitor_id) is True

    assert db.get_monitor(monitor_id) is None
    assert db.list_checks(monitor_id) == []
    assert _incidents_of(db, monitor_id) == []


def test_delete_monitor_keeps_other_monitors_checks_and_incidents(db):
    doomed = db.create_monitor(name="doomed", url="http://example.com")
    keeper = db.create_monitor(name="keeper", url="http://example.com")
    doomed_id = doomed["id"]
    keeper_id = keeper["id"]

    _fail_twice(db, doomed_id)
    _fail_twice(db, keeper_id)

    db.delete_monitor(doomed_id)

    assert len(db.list_checks(keeper_id)) == 2
    assert len(_incidents_of(db, keeper_id)) == 1

# Criterion (AC#6): ok sets up; two failed in a row set down; one failure keeps state.
import pytest

from pulseboard.db import Database


@pytest.fixture
def db(tmp_path):
    database = Database(str(tmp_path / "pulseboard.db"))
    yield database
    database.close()


@pytest.fixture
def monitor_id(db):
    return db.create_monitor("example", "http://example.test")["id"]


def _state(db, monitor_id):
    return db.get_monitor(monitor_id)["state"]


def _record(db, monitor_id, ok):
    if ok:
        db.record_check(monitor_id, True, 200, 10, None)
    else:
        db.record_check(monitor_id, False, None, 10, "boom")


def test_record_check_ok_sets_state_up(db, monitor_id):
    _record(db, monitor_id, True)
    assert _state(db, monitor_id) == "up"


def test_record_check_two_consecutive_failures_set_state_down(db, monitor_id):
    _record(db, monitor_id, True)
    _record(db, monitor_id, False)
    _record(db, monitor_id, False)
    assert _state(db, monitor_id) == "down"


def test_record_check_single_failure_keeps_state_up(db, monitor_id):
    _record(db, monitor_id, True)
    _record(db, monitor_id, False)
    assert _state(db, monitor_id) == "up"


def test_record_check_ok_after_failure_resets_so_one_failure_keeps_up(db, monitor_id):
    _record(db, monitor_id, False)
    _record(db, monitor_id, True)
    _record(db, monitor_id, False)
    assert _state(db, monitor_id) == "up"

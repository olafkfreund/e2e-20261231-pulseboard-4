"""Tests for pulseboard.db: CRUD, state machine, incidents and persistence."""

import sqlite3
import threading

import pytest

from pulseboard.db import Database, DuplicateNameError


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "test.db")
    yield database
    database.close()


def fail(db, mid, at, error="connection refused"):
    return db.record_check(mid, ok=False, status_code=None, duration_ms=5, error=error, at=at)


def ok(db, mid, at, status=200):
    return db.record_check(mid, ok=True, status_code=status, duration_ms=5, error=None, at=at)


T1 = "2027-03-01T09:00:00Z"
T2 = "2027-03-01T09:01:00Z"
T3 = "2027-03-01T09:02:00Z"
T4 = "2027-03-01T09:03:00Z"
T5 = "2027-03-01T09:04:00Z"


def test_creates_missing_file_and_parent(tmp_path):
    path = tmp_path / "sub" / "dir" / "p.db"
    Database(path).close()
    assert path.exists()


def test_create_monitor_defaults(db):
    m = db.create_monitor("  Web  ", "https://example.com")
    assert m == {
        "id": m["id"],
        "name": "Web",
        "url": "https://example.com",
        "interval_seconds": 60,
        "timeout_seconds": 5,
        "paused": False,
        "state": "unknown",
        "last_checked_at": None,
    }
    assert db.get_monitor(m["id"]) == m


def test_duplicate_name_ignores_case_and_spaces(db):
    db.create_monitor("Web", "http://a")
    with pytest.raises(DuplicateNameError):
        db.create_monitor("  wEB ", "http://b")
    assert len(db.list_monitors()) == 1


def test_get_unknown_monitor(db):
    assert db.get_monitor(999) is None


def test_list_sorted_by_name_ignoring_case(db):
    for name in ["beta", "Alpha", "gamma", "Delta"]:
        db.create_monitor(name, "http://x")
    assert [m["name"] for m in db.list_monitors()] == ["Alpha", "beta", "Delta", "gamma"]


def test_pause_resume(db):
    m = db.create_monitor("a", "http://x", interval_seconds=10, timeout_seconds=2)
    assert db.set_paused(m["id"], True)["paused"] is True
    assert db.get_monitor(m["id"])["paused"] is True
    assert db.set_paused(m["id"], False)["paused"] is False
    assert db.set_paused(999, True) is None


def test_delete_removes_checks_and_incidents(db):
    m = db.create_monitor("a", "http://x")
    other = db.create_monitor("b", "http://y")
    fail(db, m["id"], T1)
    fail(db, m["id"], T2)
    fail(db, other["id"], T1)
    fail(db, other["id"], T2)
    assert db.delete_monitor(m["id"]) is True
    assert db.get_monitor(m["id"]) is None
    assert db.list_checks(m["id"]) == []
    assert [i["monitor_id"] for i in db.list_incidents()] == [other["id"]]
    assert len(db.list_checks(other["id"])) == 2
    assert db.delete_monitor(m["id"]) is False


def test_ok_check_sets_up(db):
    m = db.create_monitor("a", "http://x")
    c = ok(db, m["id"], T1, status=302)
    assert c == {
        "id": c["id"],
        "monitor_id": m["id"],
        "at": T1,
        "ok": True,
        "status_code": 302,
        "duration_ms": 5,
        "error": None,
    }
    mon = db.get_monitor(m["id"])
    assert mon["state"] == "up"
    assert mon["last_checked_at"] == T1


def test_single_failure_keeps_state(db):
    m = db.create_monitor("a", "http://x")
    fail(db, m["id"], T1)
    assert db.get_monitor(m["id"])["state"] == "unknown"
    ok(db, m["id"], T2)
    fail(db, m["id"], T3)
    mon = db.get_monitor(m["id"])
    assert mon["state"] == "up"
    assert mon["last_checked_at"] == T3
    assert db.list_incidents() == []


def test_two_failures_go_down_and_open_incident_at_first_failure(db):
    m = db.create_monitor("a", "http://x")
    ok(db, m["id"], T1)
    fail(db, m["id"], T2)
    fail(db, m["id"], T3)
    assert db.get_monitor(m["id"])["state"] == "down"
    incidents = db.list_incidents()
    assert len(incidents) == 1
    assert incidents[0]["started_at"] == T2
    assert incidents[0]["ended_at"] is None


def test_two_failures_from_unknown_go_down(db):
    m = db.create_monitor("a", "http://x")
    fail(db, m["id"], T1)
    fail(db, m["id"], T2)
    assert db.get_monitor(m["id"])["state"] == "down"
    assert db.list_incidents(open_only=True)[0]["started_at"] == T1


def test_more_failures_do_not_open_second_incident(db):
    m = db.create_monitor("a", "http://x")
    for t in (T1, T2, T3, T4):
        fail(db, m["id"], t)
    incidents = db.list_incidents()
    assert len(incidents) == 1
    assert incidents[0]["started_at"] == T1


def test_ok_check_ends_incident(db):
    m = db.create_monitor("a", "http://x")
    fail(db, m["id"], T1)
    fail(db, m["id"], T2)
    ok(db, m["id"], T3)
    assert db.get_monitor(m["id"])["state"] == "up"
    inc = db.list_incidents()
    assert inc[0]["ended_at"] == T3
    assert db.list_incidents(open_only=True) == []
    # A new outage opens a new incident.
    fail(db, m["id"], T4)
    fail(db, m["id"], T5)
    inc = db.list_incidents()
    assert [i["started_at"] for i in inc] == [T4, T1]
    assert [i["started_at"] for i in db.list_incidents(open_only=True)] == [T4]


def test_partial_unique_index_rejects_second_open_incident(db):
    m = db.create_monitor("a", "http://x")
    fail(db, m["id"], T1)
    fail(db, m["id"], T2)
    with pytest.raises(sqlite3.IntegrityError):
        db._conn.execute(
            "INSERT INTO incidents (monitor_id, started_at) VALUES (?, ?)", (m["id"], T3)
        )


def test_record_check_for_deleted_monitor_returns_none(db):
    assert fail(db, 12345, T1) is None


def test_list_checks_newest_first_with_limit(db):
    m = db.create_monitor("a", "http://x")
    times = [f"2027-03-01T09:00:{s:02d}Z" for s in range(10)]
    for t in times:
        ok(db, m["id"], t)
    checks = db.list_checks(m["id"], limit=3)
    assert [c["at"] for c in checks] == times[::-1][:3]
    assert len(db.list_checks(m["id"])) == 10


def test_summary_counts_paused_only_as_paused(db):
    a = db.create_monitor("a", "http://x")
    b = db.create_monitor("b", "http://x")
    c = db.create_monitor("c", "http://x")
    db.create_monitor("d", "http://x")
    assert db.summary() == {"total": 4, "up": 0, "down": 0, "unknown": 4, "paused": 0}
    ok(db, a["id"], T1)
    fail(db, b["id"], T1)
    fail(db, b["id"], T2)
    ok(db, c["id"], T1)
    db.set_paused(c["id"], True)
    s = db.summary()
    assert s == {"total": 4, "up": 1, "down": 1, "unknown": 1, "paused": 1}
    assert s["up"] + s["down"] + s["unknown"] + s["paused"] == s["total"]


def test_empty_summary(db):
    assert db.summary() == {"total": 0, "up": 0, "down": 0, "unknown": 0, "paused": 0}


def test_persistence_and_open_incident_survives_restart(tmp_path):
    path = tmp_path / "p.db"
    first = Database(path)
    m = first.create_monitor("a", "http://x")
    fail(first, m["id"], T1)
    fail(first, m["id"], T2)
    first.close()

    second = Database(path)
    try:
        mon = second.get_monitor(m["id"])
        assert mon["state"] == "down"
        assert len(second.list_checks(m["id"])) == 2
        assert len(second.list_incidents(open_only=True)) == 1
        fail(second, m["id"], T3)
        assert len(second.list_incidents()) == 1
        ok(second, m["id"], T4)
        assert second.list_incidents()[0]["ended_at"] == T4
        assert second.list_incidents()[0]["started_at"] == T1
    finally:
        second.close()


def test_concurrent_record_check_keeps_one_open_incident(db):
    m = db.create_monitor("a", "http://x")
    errors = []

    def worker():
        try:
            for _ in range(20):
                fail(db, m["id"], T1)
        except sqlite3.Error as exc:  # pragma: no cover - surfaced by the assert below
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(db.list_checks(m["id"], limit=100)) == 100
    assert len(db.list_incidents(open_only=True)) == 1


def test_memory_database():
    with Database(":memory:") as mem:
        mem.create_monitor("a", "http://x")
        assert len(mem.list_monitors()) == 1

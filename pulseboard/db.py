"""SQLite storage for monitors, checks and incidents.

All state transitions (``unknown``/``up``/``down``) and incident bookkeeping happen in
:meth:`Database.record_check` inside a single transaction, so the rules hold even when
several checks finish at the same time:

* an ok check sets the state to ``up`` and ends the open incident, if any;
* a failed check directly after another failed check sets the state to ``down`` and
  opens an incident (``started_at`` = time of the first of the two failed checks),
  unless one is already open;
* a single failed check leaves the state unchanged.

A partial unique index guarantees at most one open incident per monitor.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any, Self

from pulseboard.timeutil import utcnow_str

STATE_UNKNOWN = "unknown"
STATE_UP = "up"
STATE_DOWN = "down"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS monitors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    name_key TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    interval_seconds INTEGER NOT NULL,
    timeout_seconds INTEGER NOT NULL,
    paused INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'unknown' CHECK (state IN ('unknown', 'up', 'down')),
    last_checked_at TEXT
);

CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    ok INTEGER NOT NULL,
    status_code INTEGER,
    duration_ms INTEGER NOT NULL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_checks_monitor ON checks(monitor_id, id);

CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
    started_at TEXT NOT NULL,
    ended_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_incidents_monitor ON incidents(monitor_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_incidents_one_open
    ON incidents(monitor_id) WHERE ended_at IS NULL;
"""


class DuplicateNameError(Exception):
    """Raised when a monitor name already exists (ignoring case and outer spaces)."""


def name_key(name: str) -> str:
    """Normalized form of a monitor name used for the uniqueness rule."""
    return name.strip().casefold()


def _monitor(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "url": row["url"],
        "interval_seconds": row["interval_seconds"],
        "timeout_seconds": row["timeout_seconds"],
        "paused": bool(row["paused"]),
        "state": row["state"],
        "last_checked_at": row["last_checked_at"],
    }


def _check(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "monitor_id": row["monitor_id"],
        "at": row["at"],
        "ok": bool(row["ok"]),
        "status_code": row["status_code"],
        "duration_ms": row["duration_ms"],
        "error": row["error"],
    }


def _incident(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "monitor_id": row["monitor_id"],
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
    }


class Database:
    """Thread-safe wrapper around one SQLite connection.

    The database file (and its parent directory) is created when missing. Use
    ``":memory:"`` for a throwaway database in tests.
    """

    def __init__(self, path: str | Path) -> None:
        path_str = str(path)
        if path_str != ":memory:":
            Path(path_str).parent.mkdir(parents=True, exist_ok=True)
        self.path = path_str
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path_str, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        if path_str != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        with self._lock:
            self._conn.executescript(_SCHEMA)

    # -- lifecycle -------------------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _tx(self) -> _Transaction:
        return _Transaction(self)

    # -- monitors --------------------------------------------------------------------

    def create_monitor(
        self,
        name: str,
        url: str,
        interval_seconds: int = 60,
        timeout_seconds: int = 5,
    ) -> dict[str, Any]:
        """Insert a monitor and return it. Raises :class:`DuplicateNameError`."""
        clean = name.strip()
        with self._tx() as conn:
            try:
                cur = conn.execute(
                    "INSERT INTO monitors (name, name_key, url, interval_seconds,"
                    " timeout_seconds) VALUES (?, ?, ?, ?, ?)",
                    (clean, name_key(clean), url, interval_seconds, timeout_seconds),
                )
            except sqlite3.IntegrityError as exc:
                raise DuplicateNameError(f"A monitor named '{clean}' already exists") from exc
            row = conn.execute("SELECT * FROM monitors WHERE id = ?", (cur.lastrowid,)).fetchone()
        return _monitor(row)

    def get_monitor(self, monitor_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM monitors WHERE id = ?", (monitor_id,)
            ).fetchone()
        return _monitor(row) if row else None

    def list_monitors(self) -> list[dict[str, Any]]:
        """All monitors sorted by name, ignoring case (ties by id)."""
        with self._lock:
            rows = self._conn.execute("SELECT * FROM monitors").fetchall()
        rows.sort(key=lambda r: (r["name"].casefold(), r["id"]))
        return [_monitor(r) for r in rows]

    def delete_monitor(self, monitor_id: int) -> bool:
        """Delete a monitor with its checks and incidents. Returns False if unknown."""
        with self._tx() as conn:
            conn.execute("DELETE FROM checks WHERE monitor_id = ?", (monitor_id,))
            conn.execute("DELETE FROM incidents WHERE monitor_id = ?", (monitor_id,))
            cur = conn.execute("DELETE FROM monitors WHERE id = ?", (monitor_id,))
            return cur.rowcount > 0

    def set_paused(self, monitor_id: int, paused: bool) -> dict[str, Any] | None:
        """Pause or resume a monitor. Returns the monitor, or None if unknown."""
        with self._tx() as conn:
            conn.execute("UPDATE monitors SET paused = ? WHERE id = ?", (int(paused), monitor_id))
            row = conn.execute("SELECT * FROM monitors WHERE id = ?", (monitor_id,)).fetchone()
        return _monitor(row) if row else None

    def summary(self) -> dict[str, int]:
        """Counts per state; a paused monitor counts only as ``paused``."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS total,"
                " COALESCE(SUM(paused = 0 AND state = 'up'), 0) AS up,"
                " COALESCE(SUM(paused = 0 AND state = 'down'), 0) AS down,"
                " COALESCE(SUM(paused = 0 AND state = 'unknown'), 0) AS unknown,"
                " COALESCE(SUM(paused != 0), 0) AS paused"
                " FROM monitors"
            ).fetchone()
        return {k: int(row[k]) for k in ("total", "up", "down", "unknown", "paused")}

    # -- checks ----------------------------------------------------------------------

    def record_check(
        self,
        monitor_id: int,
        ok: bool,
        status_code: int | None,
        duration_ms: int,
        error: str | None,
        at: str | None = None,
    ) -> dict[str, Any] | None:
        """Store a check result and apply the state/incident rules atomically.

        Returns the stored check, or None when the monitor no longer exists (for
        example because it was deleted while the request was in flight).
        """
        at = at or utcnow_str()
        with self._tx() as conn:
            mon = conn.execute("SELECT state FROM monitors WHERE id = ?", (monitor_id,)).fetchone()
            if mon is None:
                return None
            prev = conn.execute(
                "SELECT ok, at FROM checks WHERE monitor_id = ? ORDER BY id DESC LIMIT 1",
                (monitor_id,),
            ).fetchone()
            cur = conn.execute(
                "INSERT INTO checks (monitor_id, at, ok, status_code, duration_ms, error)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (monitor_id, at, int(ok), status_code, int(duration_ms), error),
            )
            check_id = cur.lastrowid

            state = mon["state"]
            if ok:
                state = STATE_UP
                conn.execute(
                    "UPDATE incidents SET ended_at = ? WHERE monitor_id = ? AND ended_at IS NULL",
                    (at, monitor_id),
                )
            elif prev is not None and not prev["ok"]:
                state = STATE_DOWN
                # INSERT OR IGNORE + partial unique index: never a second open incident.
                conn.execute(
                    "INSERT OR IGNORE INTO incidents (monitor_id, started_at) VALUES (?, ?)",
                    (monitor_id, prev["at"]),
                )
            conn.execute(
                "UPDATE monitors SET state = ?, last_checked_at = ? WHERE id = ?",
                (state, at, monitor_id),
            )
            row = conn.execute("SELECT * FROM checks WHERE id = ?", (check_id,)).fetchone()
        return _check(row)

    def list_checks(self, monitor_id: int, limit: int = 50) -> list[dict[str, Any]]:
        """The newest ``limit`` checks of a monitor, newest first."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM checks WHERE monitor_id = ? ORDER BY at DESC, id DESC LIMIT ?",
                (monitor_id, limit),
            ).fetchall()
        return [_check(r) for r in rows]

    # -- incidents -------------------------------------------------------------------

    def list_incidents(self, open_only: bool = False) -> list[dict[str, Any]]:
        """All incidents (or only open ones), newest first."""
        sql = "SELECT * FROM incidents"
        if open_only:
            sql += " WHERE ended_at IS NULL"
        sql += " ORDER BY started_at DESC, id DESC"
        with self._lock:
            rows = self._conn.execute(sql).fetchall()
        return [_incident(r) for r in rows]


class _Transaction:
    """Holds the database lock and wraps the block in BEGIN IMMEDIATE / COMMIT."""

    def __init__(self, db: Database) -> None:
        self._db = db

    def __enter__(self) -> sqlite3.Connection:
        self._db._lock.acquire()
        try:
            self._db._conn.execute("BEGIN IMMEDIATE")
        except BaseException:
            self._db._lock.release()
            raise
        return self._db._conn

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        conn = self._db._conn
        try:
            if exc_type is None:
                try:
                    conn.execute("COMMIT")
                except sqlite3.Error:
                    conn.execute("ROLLBACK")
                    raise
            else:
                conn.execute("ROLLBACK")
        finally:
            self._db._lock.release()

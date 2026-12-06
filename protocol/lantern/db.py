"""Lantern system database (SQLite).

One database file is the shared evidence store for the whole system:

* the SERVER writes: sessions, messages (every frame, with duplicate
  markers for retried req_ids), errors, state_changes, telemetry.
* the MONITOR writes: monitor_checks (each safety sweep), flags
  (rule violations, with the evidence rows behind them), and —
  through its control site — acknowledgements.

The safety monitor reaches its conclusions ONLY from these tables;
it is never told about incidents out of band. Schema is documented
in docs/database.md.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    session TEXT PRIMARY KEY, node_id TEXT, state TEXT,
    opened_at REAL, last_seen REAL, detached INTEGER DEFAULT 0,
    mode TEXT, mode_source TEXT, secured_capable INTEGER,
    key_fp TEXT, features_snapshot TEXT, mode_decided_at REAL,
    integrity_failures INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, session TEXT,
    direction TEXT, type TEXT, req_id TEXT, duplicate INTEGER DEFAULT 0,
    mode TEXT, integrity_status TEXT NOT NULL DEFAULT 'not_applicable');
CREATE TABLE IF NOT EXISTS mode_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, session TEXT,
    node_id TEXT, event TEXT, from_value TEXT, to_value TEXT,
    detail TEXT);
CREATE TABLE IF NOT EXISTS integrity_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, session TEXT,
    node_id TEXT, frame_type TEXT, seq INTEGER, reason TEXT,
    detail TEXT);
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, session TEXT,
    node_id TEXT, code INTEGER, name TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS state_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, session TEXT,
    event TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS telemetry (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, session TEXT,
    node_id TEXT, payload TEXT, trust_band TEXT);
CREATE TABLE IF NOT EXISTS kiln_state (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, temperature_c REAL,
    heat_dial REAL, fuel_flow REAL, door_open INTEGER,
    bake_active INTEGER, bake_elapsed_s REAL, event TEXT, detail TEXT,
    actual_c REAL);
CREATE TABLE IF NOT EXISTS monitor_checks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, rules_run INTEGER,
    flags_raised INTEGER);
CREATE TABLE IF NOT EXISTS flags (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, rule TEXT,
    session TEXT, node_id TEXT, severity TEXT, summary TEXT,
    evidence TEXT, status TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS acknowledgements (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, flag_id INTEGER,
    actor TEXT, action TEXT, note TEXT);
"""


class Database:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.commit()

    # Additive, PRAGMA-guarded migration: CREATE TABLE IF NOT EXISTS
    # does not add columns to a pre-modes database, so any missing
    # mode column is added here. Legacy rows keep NULL mode and are
    # never flagged by the mode rules.
    _ADDED_COLUMNS = {
        "sessions": [
            ("mode", "TEXT"), ("mode_source", "TEXT"),
            ("secured_capable", "INTEGER"), ("key_fp", "TEXT"),
            ("features_snapshot", "TEXT"), ("mode_decided_at", "REAL"),
            ("integrity_failures", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "messages": [
            ("mode", "TEXT"),
            ("integrity_status",
             "TEXT NOT NULL DEFAULT 'not_applicable'"),
        ],
    }

    def _migrate(self) -> None:
        for table, columns in self._ADDED_COLUMNS.items():
            existing = {row[1] for row in
                        self._conn.execute(f"PRAGMA table_info({table})")}
            for name, decl in columns:
                if name not in existing:
                    self._conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {decl}")

    def _write(self, sql: str, params: tuple) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return int(cur.lastrowid)

    # -- server writes ---------------------------------------------------
    def session_upsert(self, session, node_id, state, detached=False,
                       mode=None, mode_source=None, secured_capable=None,
                       key_fp=None, features_snapshot=None,
                       mode_decided_at=None, integrity_failures=None):
        # Mode columns are written only by the call site that knows
        # them (AUTH); every later upsert (detach, BYE, close) passes
        # None and the COALESCE update preserves the recorded mode
        # evidence instead of clobbering it.
        if features_snapshot is not None \
                and not isinstance(features_snapshot, str):
            features_snapshot = json.dumps(sorted(features_snapshot))
        if secured_capable is not None:
            secured_capable = int(bool(secured_capable))
        with self._lock:
            self._conn.execute(
                "INSERT INTO sessions (session, node_id, state, opened_at,"
                " last_seen, detached, mode, mode_source, secured_capable,"
                " key_fp, features_snapshot, mode_decided_at,"
                " integrity_failures)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,COALESCE(?,0))"
                " ON CONFLICT(session) DO UPDATE SET"
                " node_id=excluded.node_id,"
                " state=excluded.state, last_seen=excluded.last_seen,"
                " detached=excluded.detached,"
                " mode=COALESCE(excluded.mode, sessions.mode),"
                " mode_source=COALESCE(excluded.mode_source,"
                " sessions.mode_source),"
                " secured_capable=COALESCE(excluded.secured_capable,"
                " sessions.secured_capable),"
                " key_fp=COALESCE(excluded.key_fp, sessions.key_fp),"
                " features_snapshot=COALESCE(excluded.features_snapshot,"
                " sessions.features_snapshot),"
                " mode_decided_at=COALESCE(excluded.mode_decided_at,"
                " sessions.mode_decided_at),"
                # A caller passing None must not reset the count to
                # the insert-time 0 on conflict: preserve the stored
                # value unless a real count was supplied (the trailing
                # parameter repeats the caller's value for this test).
                " integrity_failures=CASE WHEN ? IS NULL THEN"
                " sessions.integrity_failures ELSE"
                " excluded.integrity_failures END",
                (session, node_id, state, time.time(), time.time(),
                 int(detached), mode, mode_source, secured_capable,
                 key_fp, features_snapshot, mode_decided_at,
                 integrity_failures, integrity_failures))
            self._conn.commit()

    def message(self, session, direction, mtype, req_id, duplicate=False,
                mode=None, integrity_status="not_applicable"):
        return self._write(
            "INSERT INTO messages (t, session, direction, type, req_id,"
            " duplicate, mode, integrity_status) VALUES (?,?,?,?,?,?,?,?)",
            (time.time(), session, direction, mtype, req_id, int(duplicate),
             mode, integrity_status))

    def update_message_integrity(self, message_id, integrity_status,
                                 mode=None):
        """Fill in the final integrity outcome for a recorded frame."""
        if message_id is None:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE messages SET integrity_status=?,"
                " mode=COALESCE(?, mode) WHERE id=?",
                (integrity_status, mode, message_id))
            self._conn.commit()

    def mode_event(self, session, node_id, event, from_value=None,
                   to_value=None, detail=""):
        """Append one row to the append-only mode_events table."""
        return self._write(
            "INSERT INTO mode_events (t, session, node_id, event,"
            " from_value, to_value, detail) VALUES (?,?,?,?,?,?,?)",
            (time.time(), session, node_id, event,
             None if from_value is None else str(from_value),
             None if to_value is None else str(to_value), detail))

    def integrity_failure(self, session, node_id, frame_type, seq,
                          reason, detail=""):
        """Record one rejected secured frame in integrity_failures."""
        return self._write(
            "INSERT INTO integrity_failures (t, session, node_id,"
            " frame_type, seq, reason, detail) VALUES (?,?,?,?,?,?,?)",
            (time.time(), session, node_id, frame_type, seq, reason,
             detail))

    def session_integrity_failure(self, session, failures: int):
        """Persist a session's cumulative integrity-failure count."""
        with self._lock:
            self._conn.execute(
                "UPDATE sessions SET integrity_failures=? WHERE session=?",
                (int(failures), session))
            self._conn.commit()

    def error(self, session, node_id, code, name, detail=""):
        return self._write(
            "INSERT INTO errors (t, session, node_id, code, name, detail)"
            " VALUES (?,?,?,?,?,?)",
            (time.time(), session, node_id, code, name, detail))

    def state_change(self, session, event, detail=""):
        return self._write(
            "INSERT INTO state_changes (t, session, event, detail)"
            " VALUES (?,?,?,?)", (time.time(), session, event, detail))

    def telemetry(self, session, node_id, payload: dict, trust_band: str):
        return self._write(
            "INSERT INTO telemetry (t, session, node_id, payload, trust_band)"
            " VALUES (?,?,?,?,?)",
            (time.time(), session, node_id, json.dumps(payload), trust_band))

    def kiln_row(self, snap: dict, event: str = "", detail: str = "",
                 actual_c: float | None = None):
        return self._write(
            "INSERT INTO kiln_state (t, temperature_c, heat_dial, fuel_flow,"
            " door_open, bake_active, bake_elapsed_s, event, detail, actual_c)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (time.time(), snap["temperature_c"], snap["heat_dial"],
             snap["fuel_flow"], int(snap["door_open"]),
             int(snap["bake_active"]), snap["bake_elapsed_s"], event,
             detail, actual_c))

    # -- monitor writes ----------------------------------------------------
    def check_run(self, rules_run: int, flags_raised: int) -> int:
        return self._write(
            "INSERT INTO monitor_checks (t, rules_run, flags_raised)"
            " VALUES (?,?,?)", (time.time(), rules_run, flags_raised))

    def flag(self, rule, session, node_id, severity, summary,
             evidence: list) -> int:
        return self._write(
            "INSERT INTO flags (t, rule, session, node_id, severity,"
            " summary, evidence) VALUES (?,?,?,?,?,?,?)",
            (time.time(), rule, session, node_id, severity, summary,
             json.dumps(evidence)))

    def acknowledge(self, flag_id: int, actor: str, action: str,
                    note: str = "") -> int:
        fid = self._write(
            "INSERT INTO acknowledgements (t, flag_id, actor, action, note)"
            " VALUES (?,?,?,?,?)",
            (time.time(), flag_id, actor, action, note))
        status = {"acknowledge": "acknowledged",
                  "dismiss": "dismissed"}.get(action)
        if status:
            with self._lock:
                self._conn.execute("UPDATE flags SET status=? WHERE id=?",
                                   (status, flag_id))
                self._conn.commit()
        return fid

    # -- reads ---------------------------------------------------------------
    def query(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def flags_list(self, status: str | None = None) -> list[dict]:
        if status:
            return self.query("SELECT * FROM flags WHERE status=? ORDER BY id",
                              (status,))
        return self.query("SELECT * FROM flags ORDER BY id")

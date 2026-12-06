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
    opened_at REAL, last_seen REAL, detached INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL, session TEXT,
    direction TEXT, type TEXT, req_id TEXT, duplicate INTEGER DEFAULT 0);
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
            self._conn.commit()

    def _write(self, sql: str, params: tuple) -> int:
        with self._lock:
            cur = self._conn.execute(sql, params)
            self._conn.commit()
            return int(cur.lastrowid)

    # -- server writes ---------------------------------------------------
    def session_upsert(self, session, node_id, state, detached=False):
        with self._lock:
            self._conn.execute(
                "INSERT INTO sessions (session, node_id, state, opened_at,"
                " last_seen, detached) VALUES (?,?,?,?,?,?)"
                " ON CONFLICT(session) DO UPDATE SET node_id=excluded.node_id,"
                " state=excluded.state, last_seen=excluded.last_seen,"
                " detached=excluded.detached",
                (session, node_id, state, time.time(), time.time(),
                 int(detached)))
            self._conn.commit()

    def message(self, session, direction, mtype, req_id, duplicate=False):
        return self._write(
            "INSERT INTO messages (t, session, direction, type, req_id,"
            " duplicate) VALUES (?,?,?,?,?,?)",
            (time.time(), session, direction, mtype, req_id, int(duplicate)))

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

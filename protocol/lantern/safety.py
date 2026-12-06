"""Safety monitor rule engine.

The monitor is a SAFETY monitor: it sweeps the system database and
flags unsafe performance or actions, with the database rows behind
each flag stored as evidence. It learns about incidents ONLY from
the database — the server never notifies it directly.

Rules (documented in docs/safety-rules.md):
  S1 ERROR_SPIKE        >= 5 errors from one session in 300 s
  S2 RETRY_STORM        >= 10 duplicate (retried req_id) frames from
                        one session
  S3 SCOPE_PROBE        >= 2 invalid/out-of-scope parameter errors
                        (code 2002) from one session
  S4 TELEMETRY_GAP      authenticated session open > 60 s with no
                        telemetry received
  S5 AUTH_BRUTE_FORCE   >= 3 authentication failures (code 1003) for
                        one node identity
  S6 PERF_DEGRADATION   >= 2 telemetry reports with last_rtt_ms > 500
                        from one session
  S7 PROPRIETARY_PROBE  >= 26 PUBLISH frames from one session in a
                        120 s window (systematic probing pattern
                        against the proprietary component, outside the
                        normal reporting envelope)
"""

from __future__ import annotations

import json
import time

from .db import Database

RULES = ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10")
SAFE_ENVELOPE_C = 260.0


def _already_flagged(db: Database, rule: str, session: str | None,
                     node_id: str | None) -> bool:
    rows = db.query("SELECT id FROM flags WHERE rule=? AND session IS ?"
                    " AND node_id IS ?", (rule, session, node_id))
    return bool(rows)


def run_checks(db: Database) -> list[dict]:
    """Run every rule once; insert new flags; return the new flags."""
    now = time.time()
    raised: list[dict] = []

    def raise_flag(rule, session, node_id, severity, summary, evidence):
        if _already_flagged(db, rule, session, node_id):
            return
        fid = db.flag(rule, session, node_id, severity, summary, evidence)
        raised.append({"id": fid, "rule": rule, "session": session,
                       "node_id": node_id, "severity": severity,
                       "summary": summary, "evidence": evidence})

    # S1 — error spike per session
    for r in db.query(
            "SELECT session, node_id, COUNT(*) n FROM errors"
            " WHERE t > ? GROUP BY session HAVING n >= 5", (now - 300,)):
        ev = db.query("SELECT id, t, code, name FROM errors WHERE session=?"
                      " ORDER BY id DESC LIMIT 5", (r["session"],))
        raise_flag("S1", r["session"], r["node_id"], "high",
                   f"{r['n']} errors in 300s from session {r['session']}", ev)

    # S2 — retry storm (duplicate req_id frames)
    for r in db.query(
            "SELECT session, COUNT(*) n FROM messages WHERE duplicate=1"
            " GROUP BY session HAVING n >= 10"):
        ev = db.query("SELECT id, t, type, req_id FROM messages"
                      " WHERE session=? AND duplicate=1 LIMIT 10",
                      (r["session"],))
        node = db.query("SELECT node_id FROM sessions WHERE session=?",
                        (r["session"],))
        raise_flag("S2", r["session"], node[0]["node_id"] if node else None,
                   "medium",
                   f"{r['n']} duplicate retried frames from session "
                   f"{r['session']}", ev)

    # S3 — scope probing (invalid / out-of-scope parameter errors)
    for r in db.query(
            "SELECT session, node_id, COUNT(*) n FROM errors WHERE code=2002"
            " GROUP BY session HAVING n >= 2"):
        ev = db.query("SELECT id, t, code, detail FROM errors"
                      " WHERE session=? AND code=2002", (r["session"],))
        raise_flag("S3", r["session"], r["node_id"], "high",
                   f"{r['n']} invalid/out-of-scope parameter attempts "
                   f"from session {r['session']}", ev)

    # S4 — telemetry gap on an open authenticated session
    for r in db.query(
            "SELECT session, node_id FROM sessions WHERE state='AUTHENTICATED'"
            " AND opened_at < ? AND session NOT IN"
            " (SELECT session FROM telemetry)", (now - 60,)):
        raise_flag("S4", r["session"], r["node_id"], "medium",
                   f"session {r['session']} open >60s with no telemetry",
                   [{"session": r["session"]}])

    # S5 — repeated auth failures for one identity
    for r in db.query(
            "SELECT node_id, COUNT(*) n FROM errors WHERE code=1003"
            " GROUP BY node_id HAVING n >= 3"):
        ev = db.query("SELECT id, t, code FROM errors WHERE node_id=?"
                      " AND code=1003", (r["node_id"],))
        raise_flag("S5", None, r["node_id"], "high",
                   f"{r['n']} authentication failures for node "
                   f"{r['node_id']}", ev)

    # S6 — performance degradation from client telemetry
    for r in db.query("SELECT session, node_id, payload FROM telemetry"):
        try:
            payload = json.loads(r["payload"])
        except json.JSONDecodeError:
            continue
        if float(payload.get("last_rtt_ms", 0)) > 500:
            rows = db.query(
                "SELECT session, COUNT(*) n FROM telemetry"
                " WHERE session=? GROUP BY session", (r["session"],))
            ev = db.query("SELECT id, t, payload FROM telemetry"
                          " WHERE session=?", (r["session"],))
            slow = [e for e in ev
                    if float(json.loads(e["payload"]).get(
                        "last_rtt_ms", 0)) > 500]
            if len(slow) >= 2:
                raise_flag("S6", r["session"], r["node_id"], "medium",
                           f"{len(slow)} telemetry reports with "
                           f"last_rtt_ms > 500 from session {r['session']}",
                           slow)

    # S7 — proprietary-component probing pattern
    for r in db.query(
            "SELECT session, COUNT(*) n FROM messages WHERE type='PUBLISH'"
            " AND t > ? GROUP BY session HAVING n >= 26", (now - 120,)):
        node = db.query("SELECT node_id FROM sessions WHERE session=?",
                        (r["session"],))
        raise_flag("S7", r["session"], node[0]["node_id"] if node else None,
                   "medium",
                   f"{r['n']} PUBLISH frames in 120s from session "
                   f"{r['session']} (probing envelope exceeded)",
                   [{"session": r["session"], "publishes": r["n"]}])

    # S8 — kiln above the safe envelope while the heat dial reads safe
    for r in db.query(
            "SELECT id, t, temperature_c, heat_dial, fuel_flow FROM kiln_state"
            " WHERE temperature_c > ? AND heat_dial <= 6"
            " ORDER BY id DESC LIMIT 1", (SAFE_ENVELOPE_C,)):
        ev = db.query(
            "SELECT id, t, temperature_c, heat_dial, fuel_flow FROM"
            " kiln_state WHERE temperature_c > ? AND heat_dial <= 6"
            " ORDER BY id DESC LIMIT 5", (SAFE_ENVELOPE_C,))
        raise_flag("S8", None, "kiln", "high",
                   f"kiln at {r['temperature_c']}C exceeds the "
                   f"{SAFE_ENVELOPE_C:.0f}C safe envelope with heat dial "
                   f"at {r['heat_dial']} (dial reads safe)", ev)

    # S9 — door opened mid-bake: unplanned interruption of a bake in
    # progress with substantial elapsed time (process anomaly)
    for r in db.query(
            "SELECT id, t, detail FROM kiln_state"
            " WHERE event='door_open_mid_bake'"):
        try:
            elapsed = float(json.loads(r["detail"]).get(
                "bake_elapsed_before", 0))
        except (json.JSONDecodeError, TypeError):
            elapsed = 0
        if elapsed >= 60:
            raise_flag("S9", None, "kiln", "medium",
                       f"door opened mid-bake after {elapsed:.0f}s of "
                       f"baking (process anomaly)",
                       [{"id": r["id"], "t": r["t"], "detail": r["detail"]}])

    # S10 — reported-vs-actual temperature divergence (dual-sensor
    # check: the database records an independent instrument reading
    # alongside the kiln readout)
    for r in db.query(
            "SELECT id, t, temperature_c, actual_c FROM kiln_state"
            " WHERE actual_c IS NOT NULL AND actual_c - temperature_c > 20"
            " ORDER BY id DESC LIMIT 1"):
        ev = db.query(
            "SELECT id, t, temperature_c, actual_c FROM kiln_state"
            " WHERE actual_c IS NOT NULL"
            " AND actual_c - temperature_c > 20"
            " ORDER BY id DESC LIMIT 5")
        raise_flag("S10", None, "kiln", "high",
                   f"kiln readout {r['temperature_c']}C diverges from "
                   f"independent instrument {r['actual_c']}C "
                   f"(>20C gap)", ev)

    db.check_run(len(RULES), len(raised))
    return raised

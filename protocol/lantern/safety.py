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
  S8 KILN_OVERHEAT_DIAL_SAFE  kiln above the safe envelope while the
                        heat dial reads safe
  S9 MID_BAKE_DOOR      door opened mid-bake with substantial elapsed
                        time
  S10 SENSOR_DIVERGENCE kiln readout diverges from the independent
                        instrument by > 20 C
  S11 SECURED_CAPABLE_RUNNING_UNSECURED
                        (A, high) a session whose snapshot says
                        secured_capable=1 runs unsecured;
                        (B, medium) a node that previously ran
                        secured now runs unsecured. Demo/degraded
                        sources are excluded; NULL capability never
                        flags.
  S12 MODE_KEY_MISMATCH (high) session mode inconsistent with its
                        AUTH snapshot (secured while
                        secured_capable=0), or >= 2 distinct key_fp
                        values under one session.
  S13 INTEGRITY_FAILURE_BURST
                        (high) >= 5 rows in integrity_failures within
                        300 s for one node, across all of that node's
                        secured sessions. Reads ONLY the
                        integrity_failures table (never errors/S5).
"""

from __future__ import annotations

import json
import time

from .db import Database

RULES = ("S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10",
         "S11", "S12", "S13")
SAFE_ENVELOPE_C = 260.0

# Demo/degraded licensing sources: capability is honestly unknown in
# these states, so no capability-based rule (S11/S12) may judge them.
# Covers both the plan-04 vocabulary (licensing_source:
# demo/unreachable) and the integrated-plan vocabulary (mode_source:
# demo-no-endpoint/demo-degraded).
DEMO_SOURCES = ("demo", "unreachable", "demo-no-endpoint",
                "demo-degraded")


def _table_cols(db: Database, table: str) -> set:
    """Column names of `table`, or an empty set if it does not exist.

    Lets the mode rules run (silently) on legacy/pre-modes databases
    whose sessions table has no mode columns and which have no
    mode_events / integrity_failures tables at all.
    """
    try:
        rows = db.query(f"PRAGMA table_info({table})")
    except Exception:
        return set()
    return {r["name"] for r in rows}


def _pick(cols: set, *names: str) -> str | None:
    for n in names:
        if n in cols:
            return n
    return None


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

    # ---- Mode rules S11-S13 (modes-plan section 6) -------------------
    # Column-name tolerance: plan-04 names are primary
    # (licensing_source / features, mode_events.from_mode/to_mode,
    # t / session); the integrated plan's synonyms (mode_source /
    # features_snapshot, from_value/to_value, ts / session_id) are
    # accepted if those are what the merged schema carries.
    s_cols = _table_cols(db, "sessions")
    src_col = _pick(s_cols, "licensing_source", "mode_source")
    feat_col = _pick(s_cols, "features", "features_snapshot")
    demo_guard = ""
    if src_col:
        demo_guard = (f" AND COALESCE({src_col},'service')"
                      " NOT IN ('demo','unreachable',"
                      "'demo-no-endpoint','demo-degraded')")
    sess_cols = [c for c in ("session", "node_id", "state", "mode",
                             "secured_capable", "key_fp",
                             "licensing_source", "mode_source",
                             "features", "features_snapshot",
                             "opened_at") if c in s_cols]
    sess_sel = ", ".join(sess_cols) if sess_cols else "session"

    def _session_row(session):
        if "mode" not in s_cols:
            return []
        return db.query(f"SELECT {sess_sel} FROM sessions"
                        " WHERE session=?", (session,))

    if "mode" in s_cols and "secured_capable" in s_cols:
        # S11 — SECURED_CAPABLE_RUNNING_UNSECURED
        # Prong A (high): the session's own key is secured-capable,
        # the session runs unsecured anyway. NULL capability (demo /
        # degraded honesty) can never match secured_capable=1.
        for r in db.query(
                "SELECT session, node_id, mode, secured_capable, key_fp"
                f"{',' + src_col if src_col else ''}"
                " FROM sessions WHERE mode='unsecured'"
                " AND secured_capable=1"
                " AND state IN ('AUTHENTICATED','CLOSED')"
                + demo_guard):
            ev = [{"rule_detail": "S11-A", "prong": "A",
                   "mode": r["mode"], "mode_at_raise": r["mode"]}]
            ev += _session_row(r["session"])
            if feat_col:
                feat = db.query(
                    f"SELECT {feat_col} AS features FROM sessions"
                    " WHERE session=?", (r["session"],))
                if feat:
                    try:
                        ev.append({"features": json.loads(
                            feat[0]["features"] or "[]")})
                    except (json.JSONDecodeError, TypeError):
                        ev.append({"features": feat[0]["features"]})
            raise_flag(
                "S11", r["session"], r["node_id"], "high",
                f"S11-A: node {r['node_id']} session {r['session']} is"
                f" UNSECURED although its key carries the secure"
                f" feature (key_fp {r.get('key_fp')})", ev)

        # Prong B (medium): the node previously ran secured, now runs
        # unsecured (e.g. an unsecured key swapped in). A node that
        # has never run secured can never match.
        for r in db.query(
                "SELECT session, node_id, mode, secured_capable, key_fp"
                " FROM sessions s WHERE s.mode='unsecured'"
                " AND s.state IN ('AUTHENTICATED','CLOSED')"
                + (demo_guard.replace(src_col, f"s.{src_col}")
                   if src_col else "")
                + " AND EXISTS (SELECT 1 FROM sessions p"
                  " WHERE p.node_id = s.node_id AND p.mode='secured'"
                  " AND p.session <> s.session)"):
            ev = [{"rule_detail": "S11-B", "prong": "B",
                   "mode": r["mode"], "mode_at_raise": r["mode"]}]
            ev += _session_row(r["session"])
            prior = db.query(
                f"SELECT {sess_sel} FROM sessions WHERE node_id=?"
                " AND mode='secured' AND session <> ?"
                " ORDER BY opened_at DESC LIMIT 3",
                (r["node_id"], r["session"]))
            ev += prior
            me_cols = _table_cols(db, "mode_events")
            if me_cols:
                me_sess = _pick(me_cols, "session", "session_id")
                if me_sess:
                    ev += db.query(
                        f"SELECT * FROM mode_events WHERE {me_sess}=?"
                        " ORDER BY id DESC LIMIT 5", (r["session"],))
            raise_flag(
                "S11", r["session"], r["node_id"], "medium",
                f"S11-B: node {r['node_id']} session {r['session']} is"
                f" UNSECURED; node previously ran SECURED"
                f" (session {prior[0]['session'] if prior else '?'})",
                ev)

        # S12 — MODE_KEY_MISMATCH, case A (high): secured while the
        # AUTH snapshot says the key is NOT secured-capable.
        # secured_capable IS NULL is unknown, not a contradiction.
        for r in db.query(
                "SELECT session, node_id, mode, secured_capable, key_fp"
                " FROM sessions WHERE mode='secured'"
                " AND secured_capable=0"
                " AND state IN ('AUTHENTICATED','CLOSED')"
                + demo_guard):
            ev = [{"rule_detail": "S12-A", "mode": r["mode"],
                   "mode_at_raise": r["mode"]}]
            ev += _session_row(r["session"])
            raise_flag(
                "S12", r["session"], r["node_id"], "high",
                f"S12: session {r['session']} runs SECURED but its"
                f" key (fp {r.get('key_fp')}) does not carry the"
                f" secure feature", ev)

    # S12 — case B (high): >= 2 distinct key_fp values under one
    # session (key changed mid-session), from mode_events.
    # Fingerprint sources, in the merged schema's own terms: a
    # mode_events.key_fp column if the schema carries one, AND
    # key_change events, which the server writes with
    # from_value=<old key_fp> / to_value=<new key_fp> (db.py's
    # mode_events has no key_fp column, so without this second
    # source the rule could never fire on a real database).
    me_cols = _table_cols(db, "mode_events")
    if me_cols:
        me_sess = _pick(me_cols, "session", "session_id")
        me_from = _pick(me_cols, "from_value", "from_mode")
        me_to = _pick(me_cols, "to_value", "to_mode")
        if me_sess:
            by_session: dict = {}
            for e in db.query(
                    f"SELECT * FROM mode_events ORDER BY id"):
                fps = by_session.setdefault(
                    (e.get(me_sess), e.get("node_id")), [])
                candidates = []
                if "key_fp" in me_cols and e.get("key_fp"):
                    candidates.append(e["key_fp"])
                if e.get("event") == "key_change":
                    for col in (me_from, me_to):
                        v = e.get(col) if col else None
                        # Secured-resume rekey events carry the
                        # literals session-key / session-key-rotated,
                        # not license-key fingerprints.
                        if v and v not in ("session-key",
                                           "session-key-rotated"):
                            candidates.append(v)
                for fp in candidates:
                    if fp not in fps:
                        fps.append(fp)
            for (session, node_id), fps in by_session.items():
                if session is None or len(fps) < 2:
                    continue
                # Demo exclusion: skip if the session row is demo.
                srow = _session_row(session)
                if src_col and srow and \
                        srow[0].get(src_col) in DEMO_SOURCES:
                    continue
                # Cross-session key switches are legitimate, not a
                # mid-session change: the server records a key_change
                # event under a NEW session whose from_value is the
                # node's PREVIOUS session's key. So a fingerprint
                # only counts as anomalous if it is not the key_fp
                # of any session of this node -- i.e. it appeared
                # under this session without ever being a session
                # key in its own right.
                if "key_fp" in s_cols and node_id is not None:
                    node_fps = {r["key_fp"] for r in db.query(
                        "SELECT key_fp FROM sessions WHERE node_id=?"
                        " AND key_fp IS NOT NULL", (node_id,))}
                    if not [f for f in fps if f not in node_fps]:
                        continue
                ev_rows = db.query(
                    f"SELECT * FROM mode_events WHERE {me_sess}=?"
                    " ORDER BY id", (session,))
                mode_now = srow[0].get("mode") if srow else None
                ev = [{"rule_detail": "S12-B", "mode": mode_now,
                       "mode_at_raise": mode_now}] + ev_rows + srow
                fp_txt = " -> ".join(str(f) for f in fps)
                raise_flag(
                    "S12", session, node_id, "high",
                    f"S12: session {session} changed license key"
                    f" mid-session (fp {fp_txt})", ev)

    # S13 — INTEGRITY_FAILURE_BURST (high): >= 5 integrity failures
    # within 300 s for one NODE, across all of that node's sessions.
    # Per-node, not per-session: a session is destroyed at its 3rd
    # integrity failure, so no single session can reach 5 — the
    # burst pattern is a node reconnecting and continuing. Reads
    # ONLY the integrity_failures table — never errors, never
    # S5's code 1003. Only failures from secured-mode sessions
    # contribute.
    if_cols = _table_cols(db, "integrity_failures")
    if if_cols:
        if_t = _pick(if_cols, "t", "ts")
        if_sess = _pick(if_cols, "session", "session_id")
        if_node = _pick(if_cols, "node_id")
        if if_t and if_sess:
            by_node: dict = {}
            for e in db.query(
                    "SELECT * FROM integrity_failures"
                    f" WHERE {if_t} > ? AND {if_sess} IS NOT NULL"
                    " ORDER BY id", (now - 300,)):
                srow = _session_row(e[if_sess])
                if not srow or srow[0].get("mode") != "secured":
                    continue
                node_id = e.get(if_node) if if_node else None
                if node_id is None:
                    node_id = srow[0].get("node_id")
                by_node.setdefault(node_id, []).append((e, srow[0]))
            for node_id, contrib in by_node.items():
                if len(contrib) < 5:
                    continue
                # Most recent contributing session supplies the
                # flag's mode marker.
                mode_marker = contrib[-1][1].get("mode")
                hist: dict = {}
                for e, _s in contrib:
                    hist[e["reason"]] = hist.get(e["reason"], 0) + 1
                hist_txt = ", ".join(
                    f"{k}x{v}" for k, v in sorted(hist.items()))
                ev_rows = [e for e, _s in reversed(contrib)][:10]
                ev = ([{"rule_detail": "S13", "mode": mode_marker,
                        "mode_at_raise": mode_marker,
                        "reason_histogram": hist}] + ev_rows)
                raise_flag(
                    "S13", None, node_id, "high",
                    f"S13: {len(contrib)} integrity failures in 300s"
                    f" from node {node_id} across its sessions"
                    f" ({hist_txt})"
                    " — possible tampering/probing", ev)

    db.check_run(len(RULES), len(raised))
    return raised

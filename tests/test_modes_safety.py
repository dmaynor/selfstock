"""Modes safety rules S11-S13 (modes-plan section 6).

Fixtures use the ACTUAL merged schema from protocol/lantern/db.py
(no fixture-local migration -- Database() already creates it):

  sessions += mode TEXT, mode_source TEXT, secured_capable INTEGER,
              key_fp TEXT, features_snapshot TEXT (JSON),
              mode_decided_at REAL, integrity_failures INTEGER
  mode_events(id, t, session, node_id, event, from_value, to_value,
              detail)   -- no key_fp column: the server records a
              key_change event with from_value=old key_fp and
              to_value=new key_fp (see server.py AUTH handling)
  integrity_failures(id, t, session, node_id, frame_type, seq,
                     reason, detail)   -- no req_id column

safety.py tolerates synonyms via PRAGMA probing
(safety._table_cols/_pick); these tests prove it works against the
real column names above.
"""
import json
import os
import sqlite3
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "protocol"))

from lantern.db import Database          # noqa: E402
from lantern.safety import RULES, run_checks  # noqa: E402


class ModesDB(unittest.TestCase):
    def setUp(self):
        fd, self.path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        # Database() creates the full merged schema (db.py SCHEMA +
        # PRAGMA-guarded migration); no fixture migration is needed
        # or wanted -- a second ALTER would collide with it.
        self.db = Database(self.path)
        self._last_fp = {}
        self.now = time.time()

    def tearDown(self):
        try:
            os.unlink(self.path)
        except OSError:
            pass

    # -- fixture writers (raw SQL = crafted DB evidence) --------------
    def _exec(self, sql, params=()):
        conn = sqlite3.connect(self.path)
        conn.execute(sql, params)
        conn.commit()
        conn.close()

    def add_session(self, session, node, mode=None, capable=None,
                    key_fp=None, source="service", state="AUTHENTICATED",
                    features=None):
        self._exec(
            "INSERT INTO sessions (session, node_id, state, opened_at,"
            " last_seen, detached, mode, mode_source, secured_capable,"
            " key_fp, features_snapshot) VALUES (?,?,?,?,?,0,?,?,?,?,?)",
            (session, node, state, self.now, self.now, mode, source,
             capable, key_fp, json.dumps(features or [])))

    def add_mode_event(self, session, node, event, from_mode, to_mode,
                       key_fp=None, capable=None):
        # Real mode_events has no key_fp column: the server writes a
        # key_change event as from_value=<old key_fp>,
        # to_value=<new key_fp>; mirror that here, tracking the
        # previous fingerprint per session.
        from_value, to_value = from_mode, to_mode
        if event == "key_change" and key_fp is not None:
            from_value = self._last_fp.get(session, from_value)
            to_value = key_fp
        if key_fp is not None:
            self._last_fp[session] = key_fp
        self._exec(
            "INSERT INTO mode_events (t, session, node_id, event,"
            " from_value, to_value, detail) VALUES (?,?,?,?,?,?,?)",
            (self.now, session, node, event, from_value, to_value, ""))

    def add_integrity(self, session, node, n, reason="bad_mac", age=10):
        for i in range(n):
            self._exec(
                "INSERT INTO integrity_failures (t, session, node_id,"
                " frame_type, seq, reason, detail)"
                " VALUES (?,?,?,?,?,?,?)",
                (self.now - age + i, session, node, "PUBLISH", i + 1,
                 reason, ""))

    def rules_raised(self, raised=None):
        if raised is None:
            raised = run_checks(self.db)
        return {f["rule"]: f for f in raised}

    # -- S11 -----------------------------------------------------------
    def test_s11a_capable_running_unsecured_high(self):
        self.add_session("s-a", "node-a", mode="unsecured", capable=1,
                         key_fp="aaaa11112222",
                         features=["publish", "secure-mode"])
        raised = self.rules_raised()
        self.assertIn("S11", raised)
        self.assertEqual(raised["S11"]["severity"], "high")
        self.assertIn("S11-A", raised["S11"]["summary"])
        self.assertTrue(raised["S11"]["evidence"])
        ev = json.dumps(raised["S11"]["evidence"])
        self.assertIn("unsecured", ev)  # mode at raise time recorded

    def test_s11b_previously_secured_now_unsecured_medium(self):
        self.add_session("s-old", "node-b", mode="secured", capable=1,
                         key_fp="bbbb11112222")
        self.add_session("s-new", "node-b", mode="unsecured", capable=0,
                         key_fp="bbbb33334444")
        raised = self.rules_raised()
        self.assertIn("S11", raised)
        self.assertEqual(raised["S11"]["session"], "s-new")
        self.assertEqual(raised["S11"]["severity"], "medium")
        self.assertIn("S11-B", raised["S11"]["summary"])
        ev = json.dumps(raised["S11"]["evidence"])
        self.assertIn("s-old", ev)
        self.assertIn("s-new", ev)

    # -- S12 -----------------------------------------------------------
    def test_s12_secured_without_capability(self):
        self.add_session("s-mis", "node-c", mode="secured", capable=0,
                         key_fp="cccc11112222", features=["publish"])
        raised = self.rules_raised()
        self.assertIn("S12", raised)
        self.assertEqual(raised["S12"]["severity"], "high")
        self.assertTrue(raised["S12"]["evidence"])

    def test_s12_key_changed_under_one_session(self):
        self.add_session("s-key", "node-d", mode="secured", capable=1,
                         key_fp="dddd11112222")
        self.add_mode_event("s-key", "node-d", "session_mode", None,
                            "secured", key_fp="dddd11112222", capable=1)
        self.add_mode_event("s-key", "node-d", "key_change", "secured",
                            "secured", key_fp="dddd99998888", capable=1)
        raised = self.rules_raised()
        self.assertIn("S12", raised)
        self.assertIn("changed license key", raised["S12"]["summary"])
        ev = json.dumps(raised["S12"]["evidence"])
        self.assertIn("dddd11112222", ev)
        self.assertIn("dddd99998888", ev)

    # -- S13 -----------------------------------------------------------
    def test_s13_burst_fires(self):
        self.add_session("s-sec", "node-e", mode="secured", capable=1,
                         key_fp="eeee11112222")
        self.add_integrity("s-sec", "node-e", 5)
        raised = self.rules_raised()
        self.assertIn("S13", raised)
        self.assertEqual(raised["S13"]["node_id"], "node-e")
        self.assertEqual(raised["S13"]["severity"], "high")
        self.assertIn("bad_mac", raised["S13"]["summary"])
        self.assertTrue(raised["S13"]["evidence"])

    def test_s13_burst_across_two_sessions_same_node_fires(self):
        # Node scope: 3 in session A + 2 in session B, same node.
        self.add_session("s-split-a", "node-split", mode="secured",
                         capable=1, key_fp="121211112222")
        self.add_session("s-split-b", "node-split", mode="secured",
                         capable=1, key_fp="121211112222")
        self.add_integrity("s-split-a", "node-split", 3)
        self.add_integrity("s-split-b", "node-split", 2)
        raised = self.rules_raised()
        self.assertIn("S13", raised)
        self.assertEqual(raised["S13"]["severity"], "high")
        self.assertEqual(raised["S13"]["node_id"], "node-split")
        self.assertIn("node", raised["S13"]["summary"])
        self.assertIn("node-split", raised["S13"]["summary"])
        ev = json.dumps(raised["S13"]["evidence"])
        self.assertIn("s-split-a", ev)
        self.assertIn("s-split-b", ev)

    def test_s13_three_in_one_session_alone_no_fire(self):
        # A single session's 3 failures (the live teardown count)
        # alone must not reach the node threshold of 5.
        self.add_session("s-three", "node-three", mode="secured",
                         capable=1, key_fp="343411112222")
        self.add_integrity("s-three", "node-three", 3)
        raised = self.rules_raised()
        self.assertNotIn("S13", raised)

    def test_s13_split_across_different_nodes_no_fire(self):
        # 3 + 2 across DIFFERENT nodes must not combine.
        self.add_session("s-x-a", "node-x", mode="secured", capable=1,
                         key_fp="565611112222")
        self.add_session("s-y-b", "node-y", mode="secured", capable=1,
                         key_fp="787811112222")
        self.add_integrity("s-x-a", "node-x", 3)
        self.add_integrity("s-y-b", "node-y", 2)
        raised = self.rules_raised()
        self.assertNotIn("S13", raised)

    def test_s13_below_threshold_no_fire(self):
        self.add_session("s-sec4", "node-f", mode="secured", capable=1,
                         key_fp="ffff11112222")
        self.add_integrity("s-sec4", "node-f", 4)
        raised = self.rules_raised()
        self.assertNotIn("S13", raised)

    def test_s13_old_failures_outside_window_no_fire(self):
        self.add_session("s-old-burst", "node-g", mode="secured",
                         capable=1, key_fp="999911112222")
        self.add_integrity("s-old-burst", "node-g", 6, age=1000)
        # age base is now-1000.. but rows are spread +i seconds, still
        # all >300s old relative to the sweep
        raised = self.rules_raised()
        self.assertNotIn("S13", raised)

    def test_s13_not_fed_by_errors_table(self):
        # Integrity failures written ONLY as errors (even code 1007)
        # must not feed S13, and must not feed S5 (which keys on 1003).
        self.add_session("s-err", "node-h", mode="secured", capable=1,
                         key_fp="888811112222")
        for i in range(6):
            self.db.error("s-err", "node-h", 1007,
                          "INTEGRITY_CHECK_FAILED", "x")
        raised = self.rules_raised()
        self.assertNotIn("S13", raised)
        self.assertNotIn("S5", raised)

    # -- Negative / honesty cases --------------------------------------
    def test_legitimate_mixed_mode_traffic_no_fire(self):
        # Secured session of a capable key (node-sec).
        self.add_session("s-1", "node-sec", mode="secured", capable=1,
                         key_fp="1111aaaa2222",
                         features=["publish", "secure-mode"])
        self.add_mode_event("s-1", "node-sec", "session_mode", None,
                            "secured", key_fp="1111aaaa2222", capable=1)
        # Unsecured session of a never-capable key (different node).
        self.add_session("s-2", "node-plain", mode="unsecured",
                         capable=0, key_fp="2222bbbb3333",
                         features=["publish"])
        self.add_mode_event("s-2", "node-plain", "session_mode", None,
                            "unsecured", key_fp="2222bbbb3333",
                            capable=0)
        # Demo session: capability honestly unknown.
        self.add_session("s-3", "node-demo", mode="unsecured",
                         capable=None, key_fp=None, source="demo")
        raised = run_checks(self.db)
        mode_rules = {f["rule"] for f in raised} & {"S11", "S12", "S13"}
        self.assertEqual(mode_rules, set(), raised)

    def test_null_capability_never_flags(self):
        self.add_session("s-n1", "node-n1", mode="unsecured",
                         capable=None, source="unreachable")
        self.add_session("s-n2", "node-n2", mode="secured",
                         capable=None, source="demo")
        raised = self.rules_raised()
        self.assertNotIn("S11", raised)
        self.assertNotIn("S12", raised)

    def test_demo_sources_excluded_from_s11_s12(self):
        # Even a capable-looking row from a demo/degraded source is
        # excluded (belt-and-braces source guard).
        self.add_session("s-d1", "node-d1", mode="unsecured", capable=1,
                         key_fp="777711112222", source="demo")
        self.add_session("s-d2", "node-d2", mode="secured", capable=0,
                         key_fp="777733334444", source="unreachable")
        raised = self.rules_raised()
        self.assertNotIn("S11", raised)
        self.assertNotIn("S12", raised)

    def test_legacy_null_rows_no_fire(self):
        # Pre-modes row: every mode column NULL.
        self.add_session("s-legacy", "node-old", mode=None, capable=None,
                         key_fp=None, source=None)
        raised = self.rules_raised()
        self.assertNotIn("S11", raised)
        self.assertNotIn("S12", raised)
        self.assertNotIn("S13", raised)

    def test_rules_run_count_is_len_rules(self):
        run_checks(self.db)
        rows = self.db.query(
            "SELECT rules_run FROM monitor_checks ORDER BY id DESC"
            " LIMIT 1")
        self.assertEqual(rows[0]["rules_run"], len(RULES))
        self.assertEqual(len(RULES), 13)

    # -- webmonitor ------------------------------------------------------
    def test_webmonitor_state_sessions_and_mode_events(self):
        from lantern.webmonitor import MonitorControl, SCRIPT
        self.add_session("s-w", "node-w", mode="secured", capable=1,
                         key_fp="666611112222")
        self.add_mode_event("s-w", "node-w", "session_mode", None,
                            "secured", key_fp="666611112222", capable=1)
        ctl = MonitorControl("127.0.0.1", 1, self.path)
        status, state = ctl.api("GET", "/api/state", None)
        self.assertEqual(status, 200)
        self.assertIn("sessions", state)
        self.assertIn("mode_events", state)
        self.assertEqual(state["sessions"][0]["mode"], "secured")
        self.assertEqual(state["mode_events"][0]["event"],
                         "session_mode")
        # Sessions & modes card: badges are word + glyph + colour +
        # border (never colour alone); filter is view-only.
        self.assertIn("Sessions &amp; modes", SCRIPT)
        self.assertIn("SECURED", SCRIPT)
        self.assertIn("UNSECURED (capable)", SCRIPT)
        self.assertIn("DEMO MODE", SCRIPT)
        self.assertIn("mode unknown", SCRIPT)
        for opt in ("All", "Secured", "Unsecured", "Demo"):
            self.assertIn(f">{opt}</option>", SCRIPT)


class TestLegacyDatabaseNoModesSchema(unittest.TestCase):
    """A pre-modes DB (no new columns/tables) must sweep cleanly."""

    def test_legacy_db_no_crash_no_mode_flags(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        try:
            db = Database(path)
            db.session_upsert("legacy-1", "node-legacy", "AUTHENTICATED")
            raised = run_checks(db)
            self.assertEqual(
                {f["rule"] for f in raised} & {"S11", "S12", "S13"},
                set())
            from lantern.webmonitor import MonitorControl
            ctl = MonitorControl("127.0.0.1", 1, path)
            status, state = ctl.api("GET", "/api/state", None)
            self.assertEqual(status, 200)
            self.assertEqual(state["mode_events"], [])
            self.assertIn("sessions", state)
        finally:
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()

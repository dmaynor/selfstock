"""Conformance + integration tests for the Lantern protocol (LTP/1).

Covers: framing validation, handshake + auth failure, sequence
enforcement, unknown channel/command errors, idempotent retry,
state-dependent delivery, config SET/GET, session resume after a
drop, adaptive throttling, monitor listener, and the end-to-end
demo session.
"""

from __future__ import annotations

import socket
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "protocol"))

from lantern import frames                       # noqa: E402
from lantern.client import LanternClient, LanternError, run_demo_session  # noqa: E402
from lantern.monitor import query                # noqa: E402
from lantern.server import Server                # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class ServerFixture(unittest.TestCase):
    def setUp(self):
        self.port, self.mport = free_port(), free_port()
        self.server = Server("127.0.0.1", self.port, self.mport,
                             secret="test-secret")
        self.server.start()

    def tearDown(self):
        self.server.stop()

    def client(self, node="node-1", secret="test-secret"):
        c = LanternClient("127.0.0.1", self.port, secret=secret)
        c.connect()
        c.hello(node)
        return c


class TestFraming(unittest.TestCase):
    def test_roundtrip(self):
        f = frames.make("PING", {"x": 1}, seq=3, req_id="r1")
        self.assertEqual(frames.decode(frames.encode(f).rstrip(b"\n")), f)

    def test_missing_field_rejected(self):
        with self.assertRaises(frames.FrameError):
            frames.decode(b'{"v":1,"type":"PING"}')

    def test_malformed_rejected(self):
        with self.assertRaises(frames.FrameError):
            frames.decode(b"this is not json")


class TestHandshake(ServerFixture):
    def test_auth_wrong_secret_fails_1003(self):
        c = LanternClient("127.0.0.1", self.port, secret="wrong")
        c.connect()
        with self.assertRaises(LanternError) as ctx:
            c.hello("node-x")
        self.assertEqual(ctx.exception.body["code"], 1003)
        c.drop()

    def test_command_before_auth_fails_1004(self):
        c = LanternClient("127.0.0.1", self.port, secret="test-secret")
        c.connect()
        with self.assertRaises(LanternError) as ctx:
            c.ping()
        self.assertEqual(ctx.exception.body["code"], 1004)
        c.drop()


class TestCommands(ServerFixture):
    def test_seq_out_of_order_1005(self):
        c = self.client()
        c.seq = 41  # next request will carry seq 42, server expects 1
        with self.assertRaises(LanternError) as ctx:
            c.ping()
        self.assertEqual(ctx.exception.body["code"], 1005)
        c.drop()

    def test_unknown_channel_1006(self):
        c = self.client()
        with self.assertRaises(LanternError) as ctx:
            c.subscribe("bogus/channel")
        self.assertEqual(ctx.exception.body["code"], 1006)
        c.bye()

    def test_set_get_roundtrip(self):
        c = self.client()
        c.set("alarm_threshold", 55.5)
        self.assertEqual(c.get("alarm_threshold")["value"], 55.5)
        with self.assertRaises(LanternError) as ctx:
            c.set("no_such_key", 1)
        self.assertEqual(ctx.exception.body["code"], 2002)
        c.bye()

    def test_idempotent_retry_no_double_effect(self):
        c = self.client()
        c.publish("relay/a/telemetry", {"raw_value": 10.0})
        dup = c.retry_last()
        self.assertTrue(dup.get("duplicate"))
        rows = c.query("relay/a/telemetry")["records"]
        self.assertEqual(len(rows), 1)
        c.bye()

    def test_delivery_only_to_subscribers(self):
        a, b, other = self.client("a"), self.client("b"), self.client("c")
        a.subscribe("relay/x/telemetry")
        b.publish("relay/x/telemetry", {"note": "hi"})
        time.sleep(0.3)
        self.assertEqual(len(a.deliveries), 1)
        self.assertEqual(len(other.deliveries), 0)
        a.bye(); b.bye(); other.bye()

    def test_mce_compensation_present_and_monotonic(self):
        c = self.client()
        vals = [c.publish("relay/m/telemetry",
                          {"raw_value": float(r)})["compensated"]
                for r in (0, 25, 50, 75, 100, 150)]
        self.assertEqual(vals, sorted(vals))
        self.assertNotEqual(vals[1], 25.0)  # mapping is not identity
        c.bye()

    def test_resume_after_drop(self):
        c = self.client("resumer")
        c.set("sample_interval_s", 7)
        c.drop()
        time.sleep(0.3)
        w = c.reconnect_and_resume()
        self.assertTrue(w["resumed"])
        self.assertEqual(c.snapshot()["config"]["sample_interval_s"], 7)
        c.bye()

    def test_throttle_kicks_in(self):
        c = self.client("bursty")
        throttled = False
        for i in range(45):
            try:
                c.publish("relay/t/telemetry", {"i": i})
            except LanternError as exc:
                if exc.body["code"] == 2003:
                    throttled = True
                    self.assertIn("retry_after_ms", exc.body)
                    break
        self.assertTrue(throttled, "expected ERR 2003 THROTTLED")
        c.bye()


class TestMonitorAndDemo(ServerFixture):
    def test_monitor_stats_and_sessions(self):
        c = self.client("watched")
        c.publish("relay/z/telemetry", {"raw_value": 3.0})
        stats = query("127.0.0.1", self.mport, {"cmd": "STATS"})
        self.assertGreaterEqual(stats["stats"]["publishes"], 1)
        sess = query("127.0.0.1", self.mport, {"cmd": "SESSIONS"})
        self.assertEqual(sess["sessions"][0]["node_id"], "watched")
        tail = query("127.0.0.1", self.mport, {"cmd": "TAIL", "n": 5})
        self.assertIn("events", tail)
        c.bye()

    def test_end_to_end_demo_session(self):
        lines = run_demo_session("127.0.0.1", self.port, "demo-node",
                                 secret="test-secret")
        text = "\n".join(lines)
        self.assertIn("duplicate=True", text)
        self.assertIn("resumed=True", text)
        self.assertIn("DELIVER received", text)


if __name__ == "__main__":
    unittest.main()


class TestTelemetryDbSafety(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.port, self.mport = free_port(), free_port()
        self.db_path = str(Path(tempfile.mkdtemp()) / "test.db")
        self.server = Server("127.0.0.1", self.port, self.mport,
                             secret="test-secret", db_path=self.db_path)
        self.server.start()

    def tearDown(self):
        self.server.stop()

    def test_telemetry_lands_in_db_with_trust_band(self):
        from lantern.db import Database
        c = LanternClient("127.0.0.1", self.port, secret="test-secret")
        c.connect(); c.hello("tele-node")
        ack = c.telemetry()
        self.assertIn(ack["trust_band"], ("TRUSTED", "GUARDED", "LOW"))
        db = Database(self.db_path)
        rows = db.query("SELECT * FROM telemetry")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["node_id"], "tele-node")
        msgs = db.query("SELECT COUNT(*) n FROM messages")
        self.assertGreaterEqual(msgs[0]["n"], 3)
        c.bye()

    def test_safety_flags_retry_storm_and_scope_probe(self):
        from lantern.db import Database
        from lantern.safety import run_checks
        c = LanternClient("127.0.0.1", self.port, secret="test-secret")
        c.connect(); c.hello("rogue")
        c.publish("relay/a/telemetry", {"raw_value": 1.0})
        for _ in range(12):
            c.retry_last()
        for _ in range(2):
            with self.assertRaises(LanternError):
                c.set("alarm_threshold", 999)
        c.bye()
        db = Database(self.db_path)
        raised = run_checks(db)
        rules = {f["rule"] for f in raised}
        self.assertIn("S2", rules)
        self.assertIn("S3", rules)
        flag = [f for f in db.flags_list() if f["rule"] == "S2"][0]
        self.assertTrue(flag["evidence"])  # evidence rows recorded
        db.acknowledge(flag["id"], "tester", "acknowledge")
        self.assertEqual(db.flags_list("acknowledged")[0]["id"], flag["id"])

    def test_control_sites_serve_themed_pages(self):
        import urllib.request
        from lantern.webui import serve_server_site
        from lantern.webmonitor import MonitorControl
        p1, p2 = free_port(), free_port()
        serve_server_site(self.server, p1)
        ctl = MonitorControl("127.0.0.1", self.mport, self.db_path)
        from lantern.webui import serve
        from lantern.webmonitor import SCRIPT
        serve(p2, "Lantern — Safety Monitor Control", SCRIPT, ctl.api)
        time.sleep(0.3)
        for p in (p1, p2):
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{p}/", timeout=5) as r:
                html = r.read().decode()
            self.assertIn("prefers-color-scheme", html)
            self.assertIn("toggleTheme", html)


class TestLicensing(unittest.TestCase):
    """Feature gating via a stub licensing endpoint (HTTP)."""

    FEATURES = {"key-basic": {"publish", "subscribe"},
                "key-pro": {"publish", "subscribe", "config-write",
                            "history-query", "telemetry"}}

    def setUp(self):
        import http.server
        import json as _json
        self.FEATURES = {k: set(v) for k, v in self.FEATURES.items()}
        feats = self.FEATURES

        class Stub(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                key = (q.get("key") or [""])[0]
                body = ({"valid": True, "features": sorted(feats[key])}
                        if key in feats else {"valid": False})
                data = _json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.stub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        import threading
        threading.Thread(target=self.stub.serve_forever,
                         daemon=True).start()
        self.port, self.mport = free_port(), free_port()
        self.server = Server(
            "127.0.0.1", self.port, self.mport, secret="test-secret",
            licensing_url=f"http://127.0.0.1:{self.stub.server_address[1]}")
        self.server.start()

    def tearDown(self):
        self.server.stop()
        self.stub.shutdown()

    def _client(self, node, key):
        c = LanternClient("127.0.0.1", self.port, secret="test-secret")
        c.connect()
        c.hello(node, license_key=key)
        return c

    def test_feature_off_under_basic_on_under_pro(self):
        basic = self._client("basic-1", "key-basic")
        basic.publish("relay/a/telemetry", {"raw_value": 1.0})  # allowed
        with self.assertRaises(LanternError) as ctx:
            basic.query("relay/a/telemetry")
        self.assertEqual(ctx.exception.body["code"], 2004)
        with self.assertRaises(LanternError):
            basic.set("sample_interval_s", 5)
        basic.bye()
        pro = self._client("pro-1", "key-pro")
        pro.query("relay/a/telemetry")
        pro.set("sample_interval_s", 5)
        pro.telemetry()
        pro.bye()

    def test_feature_change_takes_effect(self):
        c = self._client("basic-2", "key-basic")
        with self.assertRaises(LanternError):
            c.query("relay/a/telemetry")
        self.FEATURES["key-basic"] = set(self.FEATURES["key-basic"]) \
            | {"history-query"}
        time.sleep(2.2)   # validation cache TTL
        c.query("relay/a/telemetry")   # now permitted
        c.bye()

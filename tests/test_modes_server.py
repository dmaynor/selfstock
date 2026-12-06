"""Server-core tests for LTP/1 operating modes (SECURED/UNSECURED).

Raw-socket tests: the stock client at this commit does not tag
frames, so secured sessions are driven by hand with the shared
lantern.integrity constructions.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "protocol"))

from lantern import frames, integrity                    # noqa: E402
from lantern.db import Database                          # noqa: E402
from lantern.licensing import LicensingClient            # noqa: E402
from lantern.server import Server                        # noqa: E402

SECRET = "test-secret"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class RawClient:
    def __init__(self, port):
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.f = self.sock.makefile("rb")
        self.session = None
        self.nonce = None
        self.node = None
        self.key = None          # derived session key (bytes) or None
        self.welcome = None

    def send(self, frame):
        self.sock.sendall(frames.encode(frame))

    def send_tagged(self, frame):
        self.send(integrity.tag_frame(frame, self.key))

    def recv(self):
        line = self.f.readline()
        if not line:
            raise ConnectionError("server closed the connection")
        return json.loads(line)

    def hello_auth(self, node="node-1", license_key=None):
        self.node = node
        body = {"node_id": node}
        if license_key is not None:
            body["license_key"] = license_key
        self.send(frames.make("HELLO", body, seq=0, req_id="h1"))
        ch = self.recv()
        assert ch["type"] == "CHALLENGE", ch
        self.session = ch["body"]["session"]
        self.nonce = ch["body"]["nonce"]
        self.key = integrity.derive_session_key(
            SECRET, self.nonce, node, self.session)
        resp = hashlib.sha256(
            f"{self.nonce}:{SECRET}:{node}".encode()).hexdigest()
        self.send(frames.make("AUTH", {"response": resp}, seq=0,
                              req_id="a1"))
        self.welcome = self.recv()
        assert self.welcome["type"] == "WELCOME", self.welcome
        return self.welcome

    def ping(self, seq, req_id, tagged=True):
        frame = frames.make("PING", {}, seq=seq, req_id=req_id)
        if tagged:
            self.send_tagged(frame)
        else:
            self.send(frame)
        return self.recv()

    def drop(self):
        # Close the makefile first: socket.close() alone leaves the
        # fd open while a makefile exists, and the server would
        # never see the disconnect (no detach).
        try:
            self.f.close()
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


class StubLicensing(unittest.TestCase):
    FEATURES = {"key-sec": {"publish", "subscribe", "config-write",
                            "history-query", "telemetry", "secure-mode"},
                "key-plain": {"publish", "subscribe", "config-write",
                              "history-query", "telemetry"}}

    def setUp(self):
        feats = {k: set(v) for k, v in self.FEATURES.items()}

        class Stub(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                from urllib.parse import parse_qs, urlparse
                q = parse_qs(urlparse(self.path).query)
                key = (q.get("key") or [""])[0]
                body = ({"valid": True, "features": sorted(feats[key])}
                        if key in feats else {"valid": False})
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.stub = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
        threading.Thread(target=self.stub.serve_forever,
                         daemon=True).start()
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = str(Path(self.tmp.name) / "lantern.db")
        self.port, self.mport = free_port(), free_port()
        self.server = Server(
            "127.0.0.1", self.port, self.mport, secret=SECRET,
            db_path=self.db_path,
            licensing_url=f"http://127.0.0.1:{self.stub.server_address[1]}")
        self.server.start()

    def tearDown(self):
        self.server.stop()
        self.stub.shutdown()
        self.tmp.cleanup()

    def db(self, sql, params=()):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        rows = [dict(r) for r in conn.execute(sql, params)]
        conn.close()
        return rows


class TestSecuredSessions(StubLicensing):
    def test_secured_pin_and_welcome_tag(self):
        c = RawClient(self.port)
        w = c.hello_auth("sec-1", "key-sec")
        self.assertEqual(w["body"]["mode"], "secured")
        self.assertEqual(w["body"]["mode_source"], "license")
        self.assertIn("secure-mode", w["body"]["features"])
        # WELCOME itself is tagged with the derived session key.
        self.assertEqual(integrity.verify_frame(w, c.key), "verified")
        rows = self.db("SELECT * FROM sessions WHERE session=?",
                       (c.session,))
        self.assertEqual(rows[0]["mode"], "secured")
        self.assertEqual(rows[0]["mode_source"], "license")
        self.assertEqual(rows[0]["secured_capable"], 1)
        self.assertIsNotNone(rows[0]["key_fp"])
        self.assertNotIn("key-sec", str(rows[0]))  # raw key never stored
        ev = self.db("SELECT * FROM mode_events WHERE session=?",
                     (c.session,))
        self.assertEqual([e["event"] for e in ev], ["session_mode"])
        pong = c.ping(1, "p1")
        self.assertEqual(pong["type"], "PONG")
        self.assertEqual(integrity.verify_frame(pong, c.key), "verified")
        c.drop()

    def test_integrity_failures_reject_without_consuming_seq(self):
        c = RawClient(self.port)
        c.hello_auth("sec-2", "key-sec")
        err = c.ping(1, "p1", tagged=False)          # missing mac
        self.assertEqual(err["body"]["code"], 1007)
        self.assertEqual(integrity.verify_frame(err, c.key), "verified")
        bad = frames.make("PING", {}, seq=1, req_id="p2")
        bad["mac"] = "0" * 64
        c.send(bad)                                   # invalid mac
        err = c.recv()
        self.assertEqual(err["body"]["code"], 1007)
        # Neither failure consumed seq 1: a correct frame still works.
        pong = c.ping(1, "p3")
        self.assertEqual(pong["type"], "PONG")
        rows = self.db("SELECT * FROM integrity_failures WHERE session=?",
                       (c.session,))
        self.assertEqual([r["reason"] for r in rows],
                         ["missing", "invalid"])
        errs = self.db("SELECT * FROM errors WHERE code=1007")
        self.assertEqual(len(errs), 2)
        msgs = self.db(
            "SELECT integrity_status FROM messages WHERE session=? "
            "AND type='PING' ORDER BY id", (c.session,))
        self.assertEqual([m["integrity_status"] for m in msgs],
                         ["missing", "invalid", "verified"])
        c.drop()

    def test_third_failure_destroys_session(self):
        c = RawClient(self.port)
        c.hello_auth("sec-3", "key-sec")
        token = c.welcome["body"]["resume_token"]
        for i in range(3):
            err = c.ping(1, f"p{i}", tagged=False)
            self.assertEqual(err["body"]["code"], 1007)
        time.sleep(0.3)
        rows = self.db("SELECT state, integrity_failures FROM sessions "
                       "WHERE session=?", (c.session,))
        self.assertEqual(rows[0]["state"], "CLOSED")
        self.assertEqual(rows[0]["integrity_failures"], 3)
        # The destroyed session is not resumable.
        c2 = RawClient(self.port)
        c2.send(frames.make("RESUME", {"session": c.session,
                                       "resume_token": token},
                            seq=0, req_id="r1"))
        resp = c2.recv()
        self.assertEqual(resp["body"]["code"], 3002)
        c.drop()
        c2.drop()

    def test_dedup_short_circuit_before_integrity(self):
        c = RawClient(self.port)
        c.hello_auth("sec-4", "key-sec")
        frame = integrity.tag_frame(
            frames.make("PUBLISH", {"channel": "relay/a/telemetry",
                                    "payload": {"raw_value": 5.0}},
                        seq=1, req_id="pub1"), c.key)
        c.send(frame)
        self.assertEqual(c.recv()["type"], "PUBACK")
        c.send(frame)  # verbatim retry: cached response, no 2nd effect
        dup = c.recv()
        self.assertTrue(dup["body"]["duplicate"])
        q = integrity.tag_frame(
            frames.make("QUERY", {"channel": "relay/a/telemetry"},
                        seq=2, req_id="q1"), c.key)
        c.send(q)
        ack = c.recv()
        self.assertEqual(len(ack["body"]["records"]), 1)
        c.drop()

    def test_secured_resume_requires_mac_and_rotates(self):
        c = RawClient(self.port)
        c.hello_auth("sec-5", "key-sec")
        old_token = c.welcome["body"]["resume_token"]
        old_key = c.key
        c.ping(1, "p1")
        c.drop()
        time.sleep(0.4)  # let the server detach the session
        # Token alone is not sufficient.
        c2 = RawClient(self.port)
        c2.send(frames.make("RESUME", {"session": c.session,
                                       "resume_token": old_token},
                            seq=0, req_id="r1"))
        self.assertEqual(c2.recv()["body"]["code"], 3002)
        c2.drop()
        # With resume_mac: success, token + key rotate.
        c3 = RawClient(self.port)
        mac = integrity.compute_resume_mac(old_key, c.session, old_token)
        c3.send(frames.make("RESUME", {"session": c.session,
                                       "resume_token": old_token,
                                       "resume_mac": mac},
                            seq=0, req_id="r2"))
        w = c3.recv()
        self.assertEqual(w["type"], "WELCOME")
        self.assertEqual(w["body"]["mode"], "secured")
        new_token = w["body"]["resume_token"]
        self.assertNotEqual(new_token, old_token)
        new_key = integrity.rekey(old_key, c.session, new_token)
        self.assertEqual(integrity.verify_frame(w, new_key), "verified")
        c3.key = new_key
        pong = c3.ping(w["body"]["next_seq"], "p9")
        self.assertEqual(pong["type"], "PONG")
        ev = self.db("SELECT event FROM mode_events WHERE session=?",
                     (c.session,))
        self.assertIn("resume_mode", [e["event"] for e in ev])
        c3.drop()


class TestUnsecuredSessions(StubLicensing):
    def test_plain_key_unsecured_stray_mac_ignored(self):
        c = RawClient(self.port)
        w = c.hello_auth("plain-1", "key-plain")
        self.assertEqual(w["body"]["mode"], "unsecured")
        self.assertEqual(w["body"]["mode_source"], "license")
        self.assertNotIn("mac", w)
        frame = frames.make("PING", {}, seq=1, req_id="p1")
        frame["mac"] = "f" * 64     # stray tag: ignored, never verified
        c.send(frame)
        self.assertEqual(c.recv()["type"], "PONG")
        rows = self.db("SELECT mode, secured_capable FROM sessions "
                       "WHERE session=?", (c.session,))
        self.assertEqual(rows[0]["mode"], "unsecured")
        self.assertEqual(rows[0]["secured_capable"], 0)
        c.drop()

    def test_no_key_and_invalid_key_sources(self):
        c = RawClient(self.port)
        w = c.hello_auth("nokey-1")
        self.assertEqual((w["body"]["mode"], w["body"]["mode_source"]),
                         ("unsecured", "no-key"))
        c.drop()
        c2 = RawClient(self.port)
        w2 = c2.hello_auth("bad-1", "key-nope")
        self.assertEqual((w2["body"]["mode"], w2["body"]["mode_source"]),
                         ("unsecured", "invalid-key"))
        c2.drop()


class TestDemoAndUnits(unittest.TestCase):
    def test_demo_mode_is_unsecured_and_labelled(self):
        port, mport = free_port(), free_port()
        server = Server("127.0.0.1", port, mport, secret=SECRET)
        server.start()
        try:
            c = RawClient(port)
            w = c.hello_auth("demo-1")
            self.assertEqual(w["body"]["mode"], "unsecured")
            self.assertEqual(w["body"]["mode_source"], "demo-no-endpoint")
            self.assertNotIn("secure-mode", w["body"]["features"])
            self.assertNotIn("mac", w)
            pong = c.ping(1, "p1", tagged=False)
            self.assertEqual(pong["type"], "PONG")
            c.drop()
        finally:
            server.stop()

    def test_mode_for_provenance(self):
        demo = LicensingClient(None)
        self.assertEqual(demo.mode_for("anything", "n"),
                         ("unsecured", "demo-no-endpoint",
                          demo.mode_for("anything", "n")[2], None))
        self.assertNotIn("secure-mode", demo.mode_for("k", "n")[2])
        self.assertEqual(demo.features_for("k", "n"),
                         demo.mode_for("k", "n")[2])

    def test_integrity_constructions(self):
        key = integrity.derive_session_key("s", "nonce", "node", "sess")
        frame = frames.make("PING", {"a": 1}, seq=1, req_id="r")
        self.assertEqual(integrity.verify_frame(frame, key), "missing")
        tagged = integrity.tag_frame(frame, key)
        self.assertEqual(integrity.verify_frame(tagged, key), "verified")
        tagged["body"] = {"a": 2}
        self.assertEqual(integrity.verify_frame(tagged, key), "invalid")
        self.assertNotEqual(
            integrity.rekey(key, "sess", "tok2"), key)

    def test_migration_adds_mode_columns(self):
        with tempfile.TemporaryDirectory() as td:
            path = str(Path(td) / "old.db")
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE sessions (session TEXT PRIMARY "
                         "KEY, node_id TEXT, state TEXT, opened_at REAL,"
                         " last_seen REAL, detached INTEGER DEFAULT 0)")
            conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY"
                         " AUTOINCREMENT, t REAL, session TEXT,"
                         " direction TEXT, type TEXT, req_id TEXT,"
                         " duplicate INTEGER DEFAULT 0)")
            conn.execute("INSERT INTO sessions VALUES ('s1','n','CLOSED',"
                         "0,0,0)")
            conn.commit()
            conn.close()
            db = Database(path)
            sess_cols = {r["name"] for r in db.query(
                "PRAGMA table_info(sessions)")}
            self.assertTrue({"mode", "mode_source", "secured_capable",
                             "key_fp", "features_snapshot",
                             "mode_decided_at", "integrity_failures"}
                            <= sess_cols)
            rows = db.query("SELECT mode FROM sessions WHERE session='s1'")
            self.assertIsNone(rows[0]["mode"])  # legacy rows stay NULL
            # Detach/BYE-style upserts must not clobber mode columns.
            db.session_upsert("s1", "n", "AUTHENTICATED", mode="secured",
                              mode_source="license")
            db.session_upsert("s1", "n", "CLOSED")
            rows = db.query("SELECT mode FROM sessions WHERE session='s1'")
            self.assertEqual(rows[0]["mode"], "secured")


if __name__ == "__main__":
    unittest.main()

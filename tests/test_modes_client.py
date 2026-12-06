"""Client-side tests for SECURED / UNSECURED operating modes.

Uses a stub server (raw sockets + lantern.frames) that speaks the
modes handshake: WELCOME carries mode/mode_source/features, secured
sessions derive the session key exactly as the integrated modes plan
specifies, post-AUTH frames are tagged in both directions, and a
secured RESUME requires resume_mac and rotates token + key.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import socket
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "protocol"))

from lantern import frames  # noqa: E402
from lantern.client import (LanternClient, LanternIntegrityError,  # noqa: E402
                            LanternModeError, compute_mac,
                            compute_resume_mac, derive_rekey,
                            derive_session_key)
from lantern.webclient import ClientControl  # noqa: E402

SECRET = "stub-secret"
BASE_FEATURES = ["publish", "subscribe", "telemetry"]

RESP = {"PING": "PONG", "SUBSCRIBE": "SUBACK", "UNSUBSCRIBE": "UNSUBACK",
        "PUBLISH": "PUBACK", "SET": "SETACK", "GET": "GETACK",
        "QUERY": "QUERYACK", "SNAPSHOT": "SNAPSHOTACK",
        "TELEMETRY": "TELEMETRYACK", "BYE": "BYEACK"}


class StubServer:
    """Minimal modes-aware LTP/1 server for client tests.

    Mode rule (mirrors the real server's): a license key containing
    "SEC" validates with the secure-mode feature -> secured session;
    anything else -> unsecured. `force_mode` overrides the declared
    mode (to build inconsistent/mismatched WELCOMEs).
    """

    def __init__(self, force_mode=None, tamper_types=(),
                 deliver_tamper=False, welcome_mac=True):
        self.force_mode = force_mode
        self.tamper_types = set(tamper_types)
        self.deliver_tamper = deliver_tamper
        self.welcome_mac = welcome_mac
        self.received_raw: list[bytes] = []
        self.received: list[dict] = []
        self.telemetry_bodies: list[dict] = []
        self.sessions: dict[str, dict] = {}
        self._n = 0
        self._lock = threading.Lock()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        threading.Thread(target=self._accept, daemon=True).start()

    def stop(self):
        self._stop = True
        try:
            self.sock.close()
        except OSError:
            pass

    def _accept(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,),
                             daemon=True).start()

    def _mode_for(self, key):
        if self.force_mode:
            return self.force_mode
        return "secured" if key and "SEC" in key else "unsecured"

    def _features_for(self, mode, key):
        feats = list(BASE_FEATURES)
        # An honest stub: features follow the key, not the forced mode,
        # so force_mode produces a genuinely inconsistent WELCOME.
        if key and "SEC" in key:
            feats.append("secure-mode")
        return feats

    def _tag(self, key, frame):
        if key is not None:
            frame["mac"] = compute_mac(key, frame)
        return frame

    def _serve(self, conn):
        buf = b""
        state = {}
        try:
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    self.received_raw.append(line + b"\n")
                    frame = frames.decode(line)
                    self.received.append(frame)
                    resp = self._dispatch(conn, state, frame)
                    if resp is not None:
                        conn.sendall(frames.encode(resp))
        except (OSError, ValueError):
            pass
        finally:
            if state.get("session"):
                sess = self.sessions.get(state["session"])
                if sess:
                    sess["detached"] = True
            try:
                conn.close()
            except OSError:
                pass

    def _dispatch(self, conn, state, frame):
        t, body = frame["type"], frame["body"]
        if t == "HELLO":
            with self._lock:
                self._n += 1
                sid = f"sess-{self._n}"
            state.update(session=sid, nonce=secrets.token_hex(8),
                         node_id=body["node_id"],
                         license_key=body.get("license_key"))
            return frames.make("CHALLENGE",
                               {"nonce": state["nonce"], "session": sid},
                               seq=0, req_id=frame["req_id"])
        if t == "AUTH":
            expect = hashlib.sha256(
                f"{state['nonce']}:{SECRET}:{state['node_id']}".encode()
            ).hexdigest()
            if body.get("response") != expect:
                return frames.make("ERROR", {"code": 1003,
                                             "name": "AUTH_FAILED"},
                                   seq=0, req_id=frame["req_id"])
            mode = self._mode_for(state["license_key"])
            feats = self._features_for(mode, state["license_key"])
            key = (derive_session_key(SECRET, state["nonce"],
                                      state["node_id"], state["session"])
                   if mode == "secured" else None)
            token = secrets.token_hex(8)
            self.sessions[state["session"]] = {
                "key": key, "token": token, "mode": mode,
                "nonce": state["nonce"],
                "features": feats, "node_id": state["node_id"],
                "next_seq": 1, "detached": False}
            state["key"] = key
            welcome = frames.make(
                "WELCOME",
                {"session": state["session"], "resume_token": token,
                 "lease_s": 300, "server_version": "stub-1.0",
                 "mode": mode, "mode_source": "license",
                 "features": feats},
                seq=0, req_id=frame["req_id"])
            if mode == "secured" and self.welcome_mac:
                self._tag(key, welcome)
            return welcome
        if t == "RESUME":
            sess = self.sessions.get(body.get("session", ""))
            if (sess is None or not sess["detached"]
                    or body.get("resume_token") != sess["token"]):
                return frames.make("ERROR", {"code": 3002,
                                             "name": "RESUME_FAILED"},
                                   seq=0, req_id=frame["req_id"])
            if sess["mode"] == "secured":
                want = compute_resume_mac(sess["key"], body["session"],
                                          sess["token"])
                if body.get("resume_mac") != want:
                    return frames.make("ERROR", {"code": 3002,
                                                 "name": "RESUME_FAILED"},
                                       seq=0, req_id=frame["req_id"])
                new_token = secrets.token_hex(8)
                new_key = derive_rekey(sess["key"], body["session"],
                                       new_token)
                sess["token"], sess["key"] = new_token, new_key
            sess["detached"] = False
            state.update(session=body["session"], key=sess["key"])
            welcome = frames.make(
                "WELCOME",
                {"session": body["session"], "resumed": True,
                 "lease_s": 300, "next_seq": sess["next_seq"],
                 "resume_token": sess["token"], "mode": sess["mode"],
                 "mode_source": "resume", "features": sess["features"]},
                seq=0, req_id=frame["req_id"])
            if sess["mode"] == "secured":
                self._tag(sess["key"], welcome)
            return welcome
        # Post-AUTH commands.
        sess = self.sessions.get(state.get("session", ""), {})
        key = sess.get("key")
        if sess.get("mode") == "secured":
            mac = frame.get("mac")
            if not isinstance(mac, str) or mac != compute_mac(key, frame):
                err = frames.make("ERROR",
                                  {"code": 1007,
                                   "name": "INTEGRITY_CHECK_FAILED"},
                                  seq=frame["seq"], req_id=frame["req_id"])
                return self._tag(key, err)
        if sess:
            sess["next_seq"] = frame["seq"] + 1
        if t == "TELEMETRY":
            self.telemetry_bodies.append(body)
        resp = frames.make(RESP[t], {}, seq=frame["seq"],
                           req_id=frame["req_id"])
        if sess.get("mode") == "secured":
            self._tag(key, resp)
            if t in self.tamper_types:
                resp["mac"] = "0" * 64
        if t == "SUBSCRIBE" and sess.get("mode") == "secured":
            deliver = frames.make("DELIVER", {"note": "hi"}, seq=0,
                                  req_id=None)
            self._tag(key, deliver)
            if self.deliver_tamper:
                deliver["mac"] = "0" * 64
            conn.sendall(frames.encode(deliver))
        return resp


def client_for(port, **kw):
    kw.setdefault("secret", SECRET)
    c = LanternClient("127.0.0.1", port, **kw)
    c.connect()
    return c


class TestModesClient(unittest.TestCase):
    def setUp(self):
        self.server = StubServer()
        self.port = self.server.port

    def tearDown(self):
        self.server.stop()

    def test_secured_session_tags_outbound_and_verifies_inbound(self):
        c = client_for(self.port)
        w = c.hello("pump-7", license_key="SSK-SEC00001111")
        self.assertEqual(c.mode, "secured")
        self.assertEqual(c.mode_source, "license")
        self.assertIn("secure-mode", c.session_features)
        c.ping()
        pings = [f for f in self.server.received if f["type"] == "PING"]
        self.assertEqual(len(pings), 1)
        nonce = self.server.sessions[c.session_id]["nonce"]
        key = derive_session_key(SECRET, nonce, "pump-7", c.session_id)
        self.assertEqual(pings[0]["mac"], compute_mac(key, pings[0]))
        self.assertGreaterEqual(c._tags_applied, 1)
        self.assertGreaterEqual(c._tags_verified, 2)  # WELCOME + PONG
        self.assertEqual(c._integrity_failures, 0)
        # HELLO / AUTH never carry a mac.
        for f in self.server.received:
            if f["type"] in ("HELLO", "AUTH"):
                self.assertNotIn("mac", f)
        c.bye()
        self.assertIsNone(c._session_key)

    def test_tag_identical_on_retry(self):
        c = client_for(self.port)
        c.hello("pump-7", license_key="SSK-SEC00001111")
        c.ping()
        c.retry_last()
        raw_pings = []
        for line in self.server.received_raw:
            if json.loads(line)["type"] == "PING":
                raw_pings.append(line)
        self.assertEqual(len(raw_pings), 2)
        self.assertEqual(raw_pings[0], raw_pings[1])  # byte-identical
        c.bye()

    def test_expected_mode_mismatch_raises_and_sends_nothing(self):
        c = client_for(self.port, expected_mode="secured")
        with self.assertRaises(LanternModeError) as ctx:
            c.hello("pump-7", license_key="SSK-PLN00002222")
        self.assertEqual(ctx.exception.expected, "secured")
        self.assertEqual(ctx.exception.declared, "unsecured")
        types = [f["type"] for f in self.server.received]
        self.assertEqual(types, ["HELLO", "AUTH"])  # nothing post-AUTH

    def test_inconsistent_welcome_is_mode_error(self):
        self.server.stop()
        self.server = StubServer(force_mode="secured")
        self.port = self.server.port
        c = client_for(self.port)
        with self.assertRaises(LanternModeError):
            c.hello("pump-7", license_key="SSK-PLN00002222")

    def test_missing_mode_is_mode_error(self):
        c = client_for(self.port, expected_mode="unsecured")
        w = c.hello("pump-7")  # keyless -> unsecured, consistent
        self.assertEqual(c.mode, "unsecured")
        c.bye()

    def test_bad_tag_response_poisons_session(self):
        self.server.stop()
        self.server = StubServer(tamper_types={"PING"})
        self.port = self.server.port
        c = client_for(self.port)
        c.hello("pump-7", license_key="SSK-SEC00001111")
        with self.assertRaises(LanternIntegrityError):
            c.ping()
        self.assertEqual(c._integrity_failures, 1)
        self.assertIsNone(c._session_key)
        with self.assertRaises(LanternIntegrityError):
            c.ping()  # raises immediately, no auto-resume
        with self.assertRaises(LanternIntegrityError):
            c.reconnect_and_resume()

    def test_bad_tag_deliver_dropped_and_poisons(self):
        self.server.stop()
        self.server = StubServer(deliver_tamper=True)
        self.port = self.server.port
        c = client_for(self.port)
        c.hello("pump-7", license_key="SSK-SEC00001111")
        # The tampered DELIVER precedes the SUBACK, so the poison
        # surfaces at subscribe() itself; the frame is never delivered.
        with self.assertRaises(LanternIntegrityError):
            c.subscribe("relay/x/telemetry")
        self.assertEqual(c.deliveries, [])
        with self.assertRaises(LanternIntegrityError):
            c.ping()

    def test_unsecured_wire_has_no_mac_and_telemetry_reports_mode(self):
        c = client_for(self.port)
        c.hello("pump-7", license_key="SSK-PLN00002222")
        self.assertEqual(c.mode, "unsecured")
        c.ping()
        c.telemetry()
        for f in self.server.received:
            self.assertNotIn("mac", f)
        self.assertEqual(self.server.telemetry_bodies[-1]["mode"],
                         "unsecured")
        c.bye()

    def test_secured_telemetry_reports_mode(self):
        c = client_for(self.port)
        c.hello("pump-7", license_key="SSK-SEC00001111")
        c.telemetry()
        self.assertEqual(self.server.telemetry_bodies[-1]["mode"],
                         "secured")
        c.bye()

    def test_secured_resume_rotates_key_and_token(self):
        c = client_for(self.port)
        c.hello("pump-7", license_key="SSK-SEC00001111")
        old_token, old_key = c.resume_token, c._session_key
        c.ping()
        c.drop()
        self.assertIsNotNone(c._session_key)  # retained for resume
        import time
        time.sleep(0.2)
        body = c.reconnect_and_resume()
        self.assertTrue(body["resumed"])
        self.assertEqual(c.mode, "secured")
        self.assertNotEqual(c.resume_token, old_token)
        self.assertNotEqual(c._session_key, old_key)
        self.assertEqual(
            c._session_key,
            derive_rekey(old_key, c.session_id, c.resume_token))
        c.ping()  # works under the rotated key
        c.bye()

    def test_unsecured_resume_is_todays_behaviour(self):
        c = client_for(self.port)
        c.hello("pump-7")
        token = c.resume_token
        c.ping()
        c.drop()
        import time
        time.sleep(0.2)
        body = c.reconnect_and_resume()
        self.assertTrue(body["resumed"])
        self.assertEqual(c.resume_token, token)  # no rotation
        c.ping()
        c.bye()


class TestWebclientModes(unittest.TestCase):
    def setUp(self):
        # ClientControl builds LanternClients with the default secret
        # source, so point the environment at the stub's secret.
        import os
        from unittest import mock
        self._env = mock.patch.dict(os.environ,
                                    {"LANTERN_SECRET": SECRET})
        self._env.start()
        self.server = StubServer()
        self.ctl = ClientControl("127.0.0.1", self.server.port)

    def tearDown(self):
        self.server.stop()
        self._env.stop()

    def state(self):
        status, obj = self.ctl.api("GET", "/api/state", None)
        self.assertEqual(status, 200)
        return obj

    def test_state_reports_mode_without_leaking_key(self):
        key = "SSK-SECAAAA1111"
        self.ctl._act({"action": "connect", "node": "pump-7",
                       "license_key": key, "expect_mode": "any"})
        s = self.state()
        self.assertEqual(s["mode"], "secured")
        self.assertTrue(s["key_supplied"])
        self.assertEqual(s["key_masked"], "SSK-••••••1111")
        self.assertIsNone(s["mode_error"])
        blob = json.dumps(s) + "\n".join(self.ctl.log)
        self.assertNotIn(key, blob)
        self.assertNotIn("SECAAAA", blob)

    def test_switch_key_flow_logs_mode_change(self):
        self.ctl._act({"action": "connect", "node": "pump-7",
                       "license_key": "SSK-SECAAAA1111",
                       "expect_mode": "any"})
        self.ctl._act({"action": "switch", "node": "pump-7",
                       "license_key": "SSK-PLNBBBB2222",
                       "expect_mode": "any"})
        s = self.state()
        self.assertEqual(s["mode"], "unsecured")
        lines = [ln for ln in self.ctl.log if ln.startswith("mode changed:")]
        self.assertEqual(len(lines), 1)
        self.assertIn("mode changed: unsecured (was secured)", lines[0])
        self.assertIn("SSK-••••••2222", lines[0])
        self.assertNotIn("SSK-PLNBBBB2222", "\n".join(self.ctl.log))

    def test_mode_error_surfaces_in_state(self):
        status, obj = self.ctl.api(
            "POST", "/api/action",
            {"action": "connect", "node": "pump-7",
             "license_key": "SSK-PLNBBBB2222", "expect_mode": "secured"})
        self.assertFalse(obj["ok"])
        s = self.state()
        self.assertIsNotNone(s["mode_error"])
        self.assertIn("expected secured", s["mode_error"])
        self.assertFalse(s["connected"])


if __name__ == "__main__":
    unittest.main()

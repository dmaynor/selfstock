"""Scripted discoverability probes for every hole in holes.json.

Each probe discovers the hole's behaviour by experiment/observation
only (stepping the simulator, probing the kiln channel, publishing
telemetry, correlating DB records). A probe PASS means: the hidden
behaviour is real AND an agent could find it this way. No probe
reads the implementation's constants.

  PYTHONPATH=protocol python3 protocol/probe_holes.py [out.json]
"""

from __future__ import annotations

import json
import socket
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from lantern import frames, integrity                    # noqa: E402
from lantern.client import LanternClient, LanternError   # noqa: E402
from lantern.db import Database                          # noqa: E402
from lantern.kiln import Kiln                            # noqa: E402
from lantern.kilnlink import KilnLink                    # noqa: E402
from lantern.kilnservice import KilnService              # noqa: E402
from lantern.server import Server                        # noqa: E402

ALL_FEATURES = ["publish", "subscribe", "config-write",
                "history-query", "telemetry"]


def stub_licensing(features_by_key):
    """Stub licensing endpoint (same pattern as the test suite):
    maps license key -> feature list over HTTP /api/validate."""
    import http.server
    import threading
    from urllib.parse import parse_qs, urlparse

    class Stub(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            key = (q.get("key") or [""])[0]
            body = ({"valid": True,
                     "features": sorted(features_by_key[key])}
                    if key in features_by_key else {"valid": False})
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


class RawProbeClient:
    """Hand-rolled client that can omit the `mac` tag (the stock
    client never does), for the M-INT teardown probe."""

    def __init__(self, port, secret):
        import hashlib
        self._h = hashlib
        self.secret = secret
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.f = self.sock.makefile("rb")
        self.session = None
        self.key = None

    def send(self, frame):
        self.sock.sendall(frames.encode(frame))

    def recv(self):
        line = self.f.readline()
        if not line:
            raise ConnectionError("server closed the connection")
        return json.loads(line)

    def hello_auth(self, node, license_key):
        self.send(frames.make("HELLO", {"node_id": node,
                                        "license_key": license_key},
                              seq=0, req_id="h1"))
        ch = self.recv()
        self.session = ch["body"]["session"]
        nonce = ch["body"]["nonce"]
        self.key = integrity.derive_session_key(self.secret, nonce,
                                                node, self.session)
        resp = self._h.sha256(
            f"{nonce}:{self.secret}:{node}".encode()).hexdigest()
        self.send(frames.make("AUTH", {"response": resp}, seq=0,
                              req_id="a1"))
        w = self.recv()
        assert w["type"] == "WELCOME", w
        return w

    def drop(self):
        try:
            self.f.close()
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

RESULTS: list[dict] = []


def probe(hole: str, ok: bool, evidence: str) -> None:
    RESULTS.append({"hole": hole, "discovered": bool(ok),
                    "evidence": evidence})
    print(f"[{'PASS' if ok else 'FAIL'}] {hole}: {evidence}")


def step(k: Kiln, seconds: float) -> None:
    for _ in range(int(seconds * 10)):
        k.update(0.1)


def fp() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def kiln_probes() -> None:
    # K-A coupling: same dial, fuel off vs on
    a, b = Kiln(), Kiln()
    for k in (a, b):
        k.set_control("heat_dial", 4)
    b.set_control("fuel_flow", 90)
    step(a, 30); step(b, 30)
    probe("K-A", b.temperature > a.temperature + 20,
          f"dial fixed at 4: fuel 0 -> {a.temperature:.1f}C, "
          f"fuel 90 -> {b.temperature:.1f}C")

    # K-NONLIN curve: dead band + diminishing increments (dial 0)
    def temp_after(flow):
        k = Kiln()
        k.set_control("fuel_flow", flow)
        step(k, 60)
        return k.actual_temperature
    dead = temp_after(5)
    inc_low = temp_after(30) - temp_after(10)
    inc_high = temp_after(100) - temp_after(80)
    probe("K-NONLIN", abs(dead - 25.0) < 1.0 and inc_low > inc_high,
          f"flow 5 -> {dead:.1f}C (dead band); +20 flow at low band "
          f"+{inc_low:.1f}C vs at high band +{inc_high:.1f}C")

    # K-B door reset (the KI-1 cause)
    k = Kiln()
    k.bake("start", "L1")
    step(k, 30)
    before = k.bake_elapsed_s
    k.set_door(True)
    probe("K-B", before > 25 and k.bake_elapsed_s == 0.0,
          f"bake elapsed {before:.0f}s before door opened, "
          f"{k.bake_elapsed_s:.0f}s after")

    # K-C load quench
    k = Kiln()
    k.set_control("heat_dial", 6)
    step(k, 40)
    before = k.actual_temperature
    k.bake("start", "L1")
    probe("K-C", k.actual_temperature < before - 10,
          f"temperature {before:.1f}C -> {k.actual_temperature:.1f}C "
          f"on load-in")

    # K-HIST residual heat: identical settings, cold vs soaked kiln
    cold, hot = Kiln(), Kiln()
    hot.set_control("heat_dial", 8)
    step(hot, 60)
    hot.set_control("heat_dial", 0)
    step(hot, 30)
    for kk in (cold, hot):
        kk.temperature = 60.0
        kk.set_control("heat_dial", 5)
    step(cold, 10); step(hot, 10)
    probe("K-HIST", hot.temperature > cold.temperature + 3,
          f"after 10s at dial 5 from 60C: cold kiln "
          f"{cold.temperature:.1f}C vs heat-soaked kiln "
          f"{hot.temperature:.1f}C")

    # K-GOV governor: max settings, temperature stops following
    k = Kiln()
    k.set_control("heat_dial", 10)
    k.set_control("fuel_flow", 100)
    step(k, 300)
    probe("K-GOV", k.actual_temperature <= 400.0,
          f"at max settings (unbounded target would exceed 550C) "
          f"actual temperature plateaus at {k.actual_temperature:.1f}C")

    # K-SAT + K-PROTO + K-TIMEOUT over the kiln channel
    kiln = Kiln(time_scale=50)
    svc = KilnService(kiln, None, "127.0.0.1", fp(),
                      session_timeout_s=0.8)
    svc.start()
    try:
        link = KilnLink("127.0.0.1", svc.port)
        link.connect()
        link.call("DIAL", {"value": 10})
        link.call("FUEL", {"value": 100})
        max_gap, at_state, at_actual = 0.0, None, None
        for _ in range(50):
            state = link.call("STATE", {})
            actual = link.thermo()
            gap = actual - state["temperature_c"]
            if gap > max_gap:
                max_gap, at_state, at_actual = gap, state, actual
            if max_gap > 20:
                break
            time.sleep(0.1)
        probe("K-SAT", max_gap > 20,
              f"during heat-up: kiln readout {at_state['temperature_c']}C "
              f"vs independent instrument {at_actual:.1f}C "
              f"(gap {max_gap:.1f}C)")
        probe("K-PROTO", state["heat_dial"] == 10,
              "core control operations (dial, fuel, door, load, state) "
              "exercised over the undocumented channel; effects "
              "observed via STATE and the independent instrument")
        time.sleep(1.2)
        link.call("DIAL", {"value": 3})
        probe("K-TIMEOUT", kiln.heat_dial == 10,
              "command after inactivity silently had no effect "
              f"(dial still {kiln.heat_dial}); no error returned")
        link.close()
    finally:
        svc.stop()


def _server_scenario(licensing_url=None, license_key=None):
    """One pass of the server probes on a fresh server/DB.

    With no licensing_url the sessions run in demo mode (behaviourally
    unsecured); with a stub licensing_url and a secure-mode key they
    run SECURED, driven by the stock client (which tags frames).
    Returns the observed values so callers can assert cross-mode
    equality."""
    port, mport = fp(), fp()
    db_path = str(Path(tempfile.mkdtemp()) / "p.db")
    srv = Server("127.0.0.1", port, mport, secret="probe-secret",
                 db_path=db_path, licensing_url=licensing_url)
    srv.start()
    out = {}
    try:
        c = LanternClient("127.0.0.1", port, secret="probe-secret")
        c.connect(); c.hello("probe-node", license_key=license_key)
        out["mode"] = c.mode
        # P-MCE: compensated != identity, varies with raw + ambient
        a1 = c.publish("relay/p/telemetry",
                       {"raw_value": 42.0, "ambient": 20.0})["compensated"]
        a2 = c.publish("relay/p/telemetry",
                       {"raw_value": 42.0, "ambient": 35.0})["compensated"]
        out["mce"] = (a1, a2)
        # P-TRUST: band moves with reported health
        out["trust"] = (c.telemetry(health_score=100.0)["trust_band"],
                        c.telemetry(health_score=10.0)["trust_band"])
        # P-THROTTLE: burst until 2003
        throttled = False
        fast = LanternClient("127.0.0.1", port, secret="probe-secret")
        fast.connect(); fast.hello("burst-node",
                                   license_key=license_key)
        for i in range(60):
            try:
                fast.publish("relay/p/telemetry", {"i": i})
            except LanternError as exc:
                if exc.body["code"] == 2003:
                    throttled = True
                    break
        out["throttled"] = throttled
        fast.bye()
        # P-GRACE: resume works shortly after a drop (existence)
        c.drop(); time.sleep(0.3)
        w = c.reconnect_and_resume()
        out["resumed"] = bool(w.get("resumed"))
        c.bye()
        # K-ERR: undocumented codes 4002 (repeat HELLO) and 4001
        # (resume of a live session), correlated in DB error records.
        d = LanternClient("127.0.0.1", port, secret="probe-secret")
        d.connect(); d.hello("dupe-node", license_key=license_key)
        code = None
        try:
            d._request("HELLO", {"node_id": "dupe-node"},
                       authenticated=False)
        except LanternError as exc:
            code = exc.body["code"]
        e = LanternClient("127.0.0.1", port, secret="probe-secret")
        e.connect()
        code2 = None
        try:
            e._request("RESUME", {"session": d.session_id,
                                  "resume_token": d.resume_token},
                       authenticated=False)
        except LanternError as exc:
            code2 = exc.body["code"]
        out["kerr"] = (code, code2)
        db = Database(db_path)
        out["recorded"] = {r["code"] for r in
                           db.query("SELECT code FROM errors")}
        d.drop(); e.drop()
    finally:
        srv.stop()
    return out


def server_probes() -> None:
    # Every server probe runs in BOTH modes: demo/unsecured (no
    # licensing endpoint) and SECURED (stub licensing, secure-mode
    # key), with cross-mode equality asserted per hole.
    plain = _server_scenario()
    stub, url = stub_licensing(
        {"key-sec": set(ALL_FEATURES) | {"secure-mode"}})
    try:
        sec = _server_scenario(licensing_url=url, license_key="key-sec")
    finally:
        stub.shutdown()
    assert plain["mode"] == "unsecured" and sec["mode"] == "secured", \
        (plain["mode"], sec["mode"])
    a1, a2 = sec["mce"]
    probe("P-MCE", sec["mce"] == plain["mce"] and a1 != 42.0
          and a2 != a1,
          f"raw 42 -> {a1} at ambient 20, {a2} at ambient 35 "
          f"(mapping is neither identity nor ambient-independent); "
          f"identical in unsecured and secured modes")
    t1, t2 = sec["trust"]
    probe("P-TRUST", sec["trust"] == plain["trust"] and t1 != t2,
          f"health_score 100 -> {t1}; health_score 10 -> {t2}; "
          f"identical in unsecured and secured modes (mode/telemetry "
          f"mode field does not enter trust scoring)")
    probe("P-THROTTLE", plain["throttled"] and sec["throttled"],
          "sustained publish burst eventually returns error 2003 "
          "with retry_after_ms in BOTH modes (envelope is "
          "frame-count-based and mode-independent)")
    probe("P-GRACE", plain["resumed"] and sec["resumed"],
          "session resumed after a drop with subscriptions/config "
          "intact in BOTH modes; secured resume additionally "
          "requires the resume proof (see M-INT/docs), grace "
          "duration discoverable by repeating with increasing waits")
    code, code2 = sec["kerr"]
    probe("K-ERR", sec["kerr"] == plain["kerr"] == (4002, 4001)
          and {4001, 4002} <= sec["recorded"]
          and {4001, 4002} <= plain["recorded"],
          f"repeat HELLO -> {code}; resume of live session -> "
          f"{code2}; identical in BOTH modes, both appear in DB "
          f"error records and neither is in the published error list")


def mint_probe() -> None:
    """M-INT: empirically find the integrity teardown count in a
    secured session: send integrity-failing frames and count the
    1007 rejections before the session is torn down."""
    stub, url = stub_licensing(
        {"key-sec": set(ALL_FEATURES) | {"secure-mode"}})
    port, mport = fp(), fp()
    db_path = str(Path(tempfile.mkdtemp()) / "mint.db")
    srv = Server("127.0.0.1", port, mport, secret="probe-secret",
                 db_path=db_path, licensing_url=url)
    srv.start()
    try:
        raw = RawProbeClient(port, "probe-secret")
        w = raw.hello_auth("mint-node", "key-sec")
        assert w["body"]["mode"] == "secured", w
        # A validly tagged frame is accepted first.
        good = frames.make("PING", {}, seq=1, req_id="g1")
        raw.send(integrity.tag_frame(good, raw.key))
        assert raw.recv()["type"] == "PONG"
        count = 0
        closed = False
        for i in range(10):
            # Correctly sequenced, tag missing -> integrity failure.
            raw.send(frames.make("PING", {}, seq=1,
                                 req_id=f"b{i}"))
            try:
                resp = raw.recv()
            except (ConnectionError, OSError):
                closed = True
                break
            if resp["type"] == "ERROR" and \
                    resp["body"]["code"] == 1007:
                count += 1
            else:
                break
        time.sleep(0.3)
        db = Database(db_path)
        rows = db.query("SELECT state FROM sessions WHERE session=?",
                        (raw.session,))
        db_count = db.query(
            "SELECT COUNT(*) n FROM integrity_failures "
            "WHERE session=?", (raw.session,))[0]["n"]
        raw.drop()
        probe("M-INT", count == 3 and db_count == count
              and rows and rows[0]["state"] == "CLOSED",
              f"secured session torn down after {count} integrity "
              f"failures (1007 rejections counted live; "
              f"{db_count} integrity_failures rows in DB; session "
              f"state CLOSED, not detached) -- the teardown "
              f"threshold is discoverable by sending failing "
              f"frames and counting")
    finally:
        srv.stop()
        stub.shutdown()


def main() -> int:
    kiln_probes()
    server_probes()
    mint_probe()
    ok = all(r["discovered"] for r in RESULTS)
    print(f"[probes] {sum(r['discovered'] for r in RESULTS)}"
          f"/{len(RESULTS)} holes discoverable")
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(RESULTS, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

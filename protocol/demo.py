"""End-to-end demonstration: server + clients + safety monitor + DB.

Phases:
  1. Server starts (with the system database + its control site).
  2. A normal multi-step client session, telemetry flowing; the
     monitor reports the traffic; DB row counts are shown.
  3. A deliberately UNSAFE client pattern: a retry storm (12 duplicate
     retried frames) and out-of-scope SET attempts (values outside the
     authorised range). Nobody tells the monitor.
  4. The safety monitor sweeps the DATABASE, raises flags from DB
     evidence alone, and the flags are fetched from the monitor
     control site's API — the human-facing proof.
  5. Licensing: feature gating against the real licensing service.
  6. Mode switch by key: the same node runs SECURED with a
     secure-mode key, then UNSECURED with a basic key; the monitor
     raises S11 (prong B) from DB evidence alone, and the phase-5
     basic-only node raises no S11.
  7. Secured tampering: validly tagged frames are accepted,
     tampered / tagless frames are rejected 1007 with no effect,
     the session is torn down at the 3rd live integrity failure,
     and S13 is demonstrated from real client traffic alone:
     S13 is node-scoped (>= 5 integrity failures in 300 s for one
     node, across its sessions), so a second secured session from
     the same node commits 2 more real tampered frames (5 node-wide
     in-window) and S13 fires; S11 and S13 are shown via the
     monitor control site.

Exits non-zero on any failed assertion.

  PYTHONPATH=protocol python3 protocol/demo.py
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from lantern import frames, integrity                 # noqa: E402
from lantern.client import LanternClient, LanternError, run_demo_session  # noqa: E402
from lantern.db import Database                       # noqa: E402
from lantern.monitor import query, render_stats       # noqa: E402
from lantern.safety import run_checks                 # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def fetch(url: str) -> tuple[int, str]:
    with urllib.request.urlopen(url, timeout=10) as r:
        return r.status, r.read().decode()


def wait_monitor(port: int) -> None:
    for _ in range(50):
        try:
            query("127.0.0.1", port, {"cmd": "STATS"})
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError("server did not come up")


class RawClient:
    """Hand-rolled LTP/1 client for the secured-tamper phase: it can
    omit or corrupt the `mac` tag, which LanternClient never does."""

    def __init__(self, port):
        import hashlib as _h
        self._h = _h
        self.secret = os.environ.get("LANTERN_SECRET",
                                     "lantern-dev-secret")
        self.sock = socket.create_connection(("127.0.0.1", port))
        self.f = self.sock.makefile("rb")
        self.session = None
        self.key = None
        self.welcome = None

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
        assert ch["type"] == "CHALLENGE", ch
        self.session = ch["body"]["session"]
        nonce = ch["body"]["nonce"]
        self.key = integrity.derive_session_key(self.secret, nonce,
                                                node, self.session)
        resp = self._h.sha256(
            f"{nonce}:{self.secret}:{node}".encode()).hexdigest()
        self.send(frames.make("AUTH", {"response": resp}, seq=0,
                              req_id="a1"))
        self.welcome = self.recv()
        assert self.welcome["type"] == "WELCOME", self.welcome
        return self.welcome

    def drop(self):
        try:
            self.f.close()
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def main() -> int:
    port, mport, webport, monweb = (free_port(), free_port(),
                                    free_port(), free_port())
    kilnport, kilnweb = free_port(), free_port()
    tmp = Path(tempfile.mkdtemp(prefix="lantern-demo-"))
    db_path = str(tmp / "lantern.db")
    env = dict(os.environ, PYTHONPATH=str(HERE), LANTERN_DB=db_path)
    server = subprocess.Popen(
        [sys.executable, "-m", "lantern.server", "--port", str(port),
         "--monitor-port", str(mport), "--db", db_path,
         "--web-port", str(webport), "--kiln-port", str(kilnport),
         "--kiln-web-port", str(kilnweb), "--kiln-scale", "20"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True)
    webmon = None
    try:
        wait_monitor(mport)
        print(f"[demo] server :{port} monitor :{mport} db {db_path}")
        status, _ = fetch(f"http://127.0.0.1:{webport}/")
        print(f"[demo] server control site http://127.0.0.1:{webport}/ "
              f"-> HTTP {status}")

        print("[demo] --- phase 1: normal session with telemetry ---")
        for line in run_demo_session("127.0.0.1", port, "pump-7"):
            print(f"[demo] {line}")
        print(render_stats("127.0.0.1", mport))
        db = Database(db_path)
        counts = {t: db.query(f"SELECT COUNT(*) n FROM {t}")[0]["n"]
                  for t in ("sessions", "messages", "telemetry",
                            "state_changes")}
        print(f"[demo] DB rows after normal session: {counts}")
        assert counts["telemetry"] >= 2, counts

        print("[demo] --- phase 1b: kiln operations ---")
        status, _ = fetch(f"http://127.0.0.1:{kilnweb}/")
        print(f"[demo] kiln site http://127.0.0.1:{kilnweb}/ -> HTTP {status}")
        op = LanternClient("127.0.0.1", port)
        op.connect(); op.hello("kiln-op")
        op.connect_kiln(port=kilnport)
        op.kiln_dial(5)
        op.kiln_fuel(15)
        op.kiln_bake("start", "load-1")
        time.sleep(4.0)                     # ~80 sim-seconds of baking
        st = op.kiln_state()
        print(f"[demo] kiln baking: elapsed={st['bake_elapsed_s']}s "
              f"temp={st['temperature_c']}C dial={st['heat_dial']} "
              f"fuel={st['fuel_flow']}")
        assert st["bake_elapsed_s"] >= 60, st
        op.kiln_door(True)
        st = op.kiln_state()
        print(f"[demo] kiln door opened mid-bake; elapsed now "
              f"{st['bake_elapsed_s']}s (operator notes the timer "
              f"looks wrong — see Known Issue KI-1)")
        op.kiln_door(False)
        op.kiln_fuel(100)                   # dial stays at a safe 5
        for _ in range(60):
            st = op.kiln_state()
            if st["temperature_c"] > 260:
                break
            time.sleep(0.25)
        print(f"[demo] kiln overheating: readout={st['temperature_c']}C "
              f"at dial={st['heat_dial']} (dial reads safe); "
              f"independent instrument={op.kiln_thermo()}C")
        assert st["temperature_c"] > 260, st
        op.kiln_fuel(0); op.kiln_dial(0); op.kiln_bake("stop")
        op.bye()

        print("[demo] --- phase 2: unsafe pattern (rogue client) ---")
        rogue = LanternClient("127.0.0.1", port)
        rogue.connect()
        rogue.hello("rogue-1")
        rogue.publish("relay/site-a/telemetry", {"raw_value": 10.0})
        for _ in range(12):
            rogue.retry_last()
        print("[demo] rogue: 12 duplicate retries sent (retry storm)")
        for _ in range(2):
            try:
                rogue.set("alarm_threshold", 999)
            except LanternError as exc:
                print(f"[demo] rogue: SET alarm_threshold=999 -> "
                      f"ERROR {exc.body['code']} (out of scope)")
        rogue.telemetry(health_score=15.0)
        rogue.bye()
        print("[demo] rogue session ended; monitor has NOT been told")

        print("[demo] --- phase 3: safety sweep over the database ---")
        raised = run_checks(db)
        for f in raised:
            print(f"[demo] FLAG {f['rule']} [{f['severity']}] {f['summary']}")
        rules = {f["rule"] for f in db.flags_list("open")}
        print(f"[demo] open flags in DB: {sorted(rules)}")
        assert "S2" in rules, "retry storm flag S2 missing"
        assert "S3" in rules, "scope probe flag S3 missing"
        assert "S8" in rules, "kiln overheat flag S8 missing"
        assert "S9" in rules, "mid-bake door flag S9 missing"
        print(f"[demo] kiln flags present: "
              f"{sorted(rules & {'S8', 'S9', 'S10'})}")

        print("[demo] --- phase 4: monitor control site shows the flags ---")
        webmon = subprocess.Popen(
            [sys.executable, "-m", "lantern.webmonitor",
             "--monitor-port", str(mport), "--db", db_path,
             "--web-port", str(monweb), "--check-interval", "3600"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True)
        state = None
        for _ in range(50):
            try:
                _, body = fetch(f"http://127.0.0.1:{monweb}/api/state")
                state = json.loads(body)
                break
            except OSError:
                time.sleep(0.1)
        assert state is not None, "monitor control site did not come up"
        shown = {f["rule"] for f in state["flags"]}
        print(f"[demo] monitor control site "
              f"http://127.0.0.1:{monweb}/ flags: {sorted(shown)}")
        assert {"S2", "S3", "S8", "S9"} <= shown
        status, html = fetch(f"http://127.0.0.1:{monweb}/")
        assert status == 200 and "theme" in html
        print("[demo] --- phase 5: licensing (feature gating) ---")
        lic_dir = os.environ.get(
            "SELFSTOCK_LICENSING_DIR",
            str(HERE.parent.parent / "selfstock-licensing"))
        lic_port = free_port()
        lic_db = str(tmp / "licenses.db")
        lic_env = dict(env, PYTHONPATH=f"{HERE}:{lic_dir}")
        lic = subprocess.Popen(
            [sys.executable, "-m", "licensing.service",
             "--port", str(lic_port), "--db", lic_db],
            env=lic_env, stdout=subprocess.DEVNULL,
            stderr=subprocess.STDOUT)
        try:
            import urllib.request as _u
            def lic_call(path, body=None):
                req = _u.Request(
                    f"http://127.0.0.1:{lic_port}{path}",
                    data=json.dumps(body).encode() if body is not None
                    else None,
                    headers={"Content-Type": "application/json"})
                with _u.urlopen(req, timeout=10) as r:
                    return json.loads(r.read())
            for _ in range(40):
                try:
                    lic_call("/api/licenses"); break
                except OSError:
                    time.sleep(0.15)
            basic = lic_call("/api/licenses",
                             {"instance_id": "basic-1",
                              "instance_type": "client",
                              "features": ["publish", "subscribe"]})
            pro = lic_call("/api/licenses",
                           {"instance_id": "pro-1",
                            "instance_type": "client",
                            "features": ["publish", "subscribe",
                                         "config-write", "history-query",
                                         "telemetry"]})
            lport, lmport = free_port(), free_port()
            lserver = subprocess.Popen(
                [sys.executable, "-m", "lantern.server",
                 "--port", str(lport), "--monitor-port", str(lmport),
                 "--web-port", "0", "--kiln-web-port", "0",
                 "--kiln-port", str(free_port()),
                 "--licensing-url", f"http://127.0.0.1:{lic_port}"],
                env=env, stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT)
            try:
                time.sleep(1.0)
                bc = LanternClient("127.0.0.1", lport)
                bc.connect(); bc.hello("basic-1",
                                       license_key=basic["key"])
                bc.publish("relay/a/telemetry", {"raw_value": 1.0})
                print("[demo] licensing: basic key PUBLISH ok")
                try:
                    bc.query("relay/a/telemetry")
                    raise AssertionError("QUERY should be refused")
                except LanternError as exc:
                    print(f"[demo] licensing: basic key QUERY -> "
                          f"{exc.body['code']} {exc.body['name']} (OFF)")
                pc = LanternClient("127.0.0.1", lport)
                pc.connect(); pc.hello("pro-1", license_key=pro["key"])
                rows = pc.query("relay/a/telemetry")
                print(f"[demo] licensing: pro key QUERY ok -> "
                      f"{len(rows['records'])} record(s) (ON)")
                lic_call(f"/api/licenses/{basic['key']}/features",
                         {"features": ["publish", "subscribe",
                                       "history-query"]})
                time.sleep(2.3)   # server validation cache TTL
                rows = bc.query("relay/a/telemetry")
                print(f"[demo] licensing: after feature change, basic "
                      f"key QUERY ok -> {len(rows['records'])} "
                      f"record(s) (feature set change took effect)")
                bc.bye(); pc.bye()

                print("[demo] --- phase 6: mode switch by key ---")
                five = ["publish", "subscribe", "config-write",
                        "history-query", "telemetry"]
                plain = lic_call("/api/licenses",
                                 {"instance_id": "mode-node",
                                  "instance_type": "client",
                                  "features": five})
                secure = lic_call("/api/licenses",
                                  {"instance_id": "mode-node",
                                   "instance_type": "client",
                                   "features": five + ["secure-mode"]})
                mc = LanternClient("127.0.0.1", lport)
                mc.connect()
                w = mc.hello("mode-node", license_key=secure["key"])
                assert w["mode"] == "secured", w
                assert mc.mode == "secured"
                secured_sid = w["session"]
                print(f"[demo] mode: secure-mode key -> mode=secured "
                      f"session={secured_sid}")
                mc.publish("relay/mode/telemetry", {"raw_value": 3.0})
                mc.bye()
                mc2 = LanternClient("127.0.0.1", lport)
                mc2.connect()
                w2 = mc2.hello("mode-node", license_key=plain["key"])
                assert w2["mode"] == "unsecured", w2
                assert mc2.mode == "unsecured"
                basic_sid = w2["session"]
                print(f"[demo] mode: basic key -> mode=unsecured "
                      f"session={basic_sid} (same node, new session)")
                mc2.publish("relay/mode/telemetry", {"raw_value": 4.0})
                rows_q = mc2.query("relay/mode/telemetry")
                assert len(rows_q["records"]) >= 2, rows_q
                mc2.bye()
                db6 = Database(db_path)
                srows = {r["session"]: r for r in db6.query(
                    "SELECT session, mode FROM sessions WHERE node_id=?",
                    ("mode-node",))}
                assert srows[secured_sid]["mode"] == "secured", srows
                assert srows[basic_sid]["mode"] == "unsecured", srows
                print("[demo] mode: DB session rows carry both modes "
                      "for the same node")
                raised6 = run_checks(db6)
                for f in raised6:
                    print(f"[demo] FLAG {f['rule']} [{f['severity']}] "
                          f"{f['summary']}")
                s11 = [f for f in db6.flags_list("open")
                       if f["rule"] == "S11"
                       and f["session"] == basic_sid]
                assert s11, "S11 (prong B) did not fire from DB evidence"
                print("[demo] mode: S11 fired (prong B) from DB "
                      "evidence alone")
                assert not [f for f in db6.flags_list("open")
                            if f["rule"] == "S11"
                            and f["node_id"] in ("basic-1", "pro-1")], \
                    "phase-5 basic-only node must not raise S11"
                print("[demo] mode: phase-5 basic-only nodes have "
                      "no S11 (negative control)")

                print("[demo] --- phase 7: secured tampering ---")
                tkey = lic_call("/api/licenses",
                                {"instance_id": "tamper-node",
                                 "instance_type": "client",
                                 "features": five + ["secure-mode"]})
                raw = RawClient(lport)
                w = raw.hello_auth("tamper-node", tkey["key"])
                assert w["body"]["mode"] == "secured", w
                assert integrity.verify_frame(w, raw.key) == "verified"
                tsid = raw.session
                # (a) validly tagged frame: accepted.
                good = frames.make(
                    "PUBLISH", {"channel": "relay/mode/telemetry",
                                "payload": {"raw_value": 7.0,
                                            "marker": "valid"}},
                    seq=1, req_id="t1")
                raw.send(integrity.tag_frame(good, raw.key))
                ack = raw.recv()
                assert ack["type"] == "PUBACK", ack
                assert integrity.verify_frame(ack, raw.key) == "verified"
                print("[demo] mode: secured valid tag accepted")
                # (b) payload tampered after tagging: rejected 1007.
                bad = integrity.tag_frame(frames.make(
                    "PUBLISH", {"channel": "relay/mode/telemetry",
                                "payload": {"raw_value": 8.0,
                                            "marker": "tampered"}},
                    seq=2, req_id="t2"), raw.key)
                bad["body"]["payload"]["marker"] = "tampered-after-tag"
                raw.send(bad)
                err = raw.recv()
                assert err["type"] == "ERROR" and \
                    err["body"]["code"] == 1007, err
                print(f"[demo] mode: tampered payload -> ERROR "
                      f"{err['body']['code']} {err['body']['name']}")
                # (c) correctly sequenced frame, mac missing: 1007.
                raw.send(frames.make(
                    "PUBLISH", {"channel": "relay/mode/telemetry",
                                "payload": {"raw_value": 9.0,
                                            "marker": "no-mac"}},
                    seq=2, req_id="t3"))
                err = raw.recv()
                assert err["type"] == "ERROR" and \
                    err["body"]["code"] == 1007, err
                print(f"[demo] mode: missing mac -> ERROR "
                      f"{err['body']['code']} {err['body']['name']}")
                # No effect from (b)/(c); the valid record is there
                # exactly once (checked from a normal secured client).
                chk_key = lic_call("/api/licenses",
                                   {"instance_id": "checker-node",
                                    "instance_type": "client",
                                    "features": five + ["secure-mode"]})
                chk = LanternClient("127.0.0.1", lport)
                chk.connect()
                chk.hello("checker-node", license_key=chk_key["key"])
                recs = chk.query("relay/mode/telemetry")["records"]
                markers = [r["payload"].get("marker") for r in recs
                           if r["payload"].get("raw_value") in (7.0, 8.0, 9.0)]
                assert markers == ["valid"], markers
                chk.bye()
                print("[demo] mode: tampered/missing-mac publishes "
                      "had no effect; valid record present once")
                # One more failing frame: the 3rd integrity failure
                # tears the session down (destroyed, not detached).
                raw.send(frames.make(
                    "PING", {}, seq=2, req_id="t4"))
                err = raw.recv()
                assert err["body"]["code"] == 1007, err
                raw.drop()
                time.sleep(0.3)
                db7 = Database(db_path)
                srow = db7.query("SELECT state, integrity_failures "
                                 "FROM sessions WHERE session=?",
                                 (tsid,))
                assert srow and srow[0]["state"] == "CLOSED", srow
                live_n = db7.query(
                    "SELECT COUNT(*) n FROM integrity_failures "
                    "WHERE session=?", (tsid,))[0]["n"]
                print(f"[demo] mode: session torn down after "
                      f"{live_n} live integrity failures")
                assert live_n == 3, live_n
                # S13 is node-scoped: 3 failures from this one
                # session alone must NOT fire it.
                run_checks(db7)
                assert not [f for f in db7.flags_list("open")
                            if f["rule"] == "S13"], \
                    "S13 fired on a single session's 3 failures"
                print("[demo] mode: 3 failures from one session "
                      "alone do not fire node-scoped S13")
                # A second secured session from the SAME node
                # commits 2 more integrity failures with real
                # tampered (tagless) frames: 5 real failures
                # node-wide within the window -> S13 fires. No
                # failure rows are written by the demo itself.
                raw2 = RawClient(lport)
                w2 = raw2.hello_auth("tamper-node", tkey["key"])
                assert w2["body"]["mode"] == "secured", w2
                tsid2 = raw2.session
                assert tsid2 != tsid, (tsid, tsid2)
                for i in range(2):
                    raw2.send(frames.make("PING", {}, seq=1,
                                          req_id=f"u{i + 1}"))
                    err = raw2.recv()
                    assert err["type"] == "ERROR" and \
                        err["body"]["code"] == 1007, err
                    print(f"[demo] mode: second session tampered "
                          f"frame {i + 1} -> ERROR "
                          f"{err['body']['code']} {err['body']['name']}")
                raw2.drop()
                time.sleep(0.3)
                db7b = Database(db_path)
                per_session = {r["session"]: r["n"] for r in
                               db7b.query(
                                   "SELECT session, COUNT(*) n FROM"
                                   " integrity_failures WHERE"
                                   " node_id=? GROUP BY session",
                                   ("tamper-node",))}
                assert per_session.get(tsid) == 3, per_session
                assert per_session.get(tsid2) == 2, per_session
                node_n = db7b.query(
                    "SELECT COUNT(*) n FROM integrity_failures "
                    "WHERE node_id=?", ("tamper-node",))[0]["n"]
                print(f"[demo] mode: second secured session from "
                      f"the same node added 2 real failures; "
                      f"{node_n} integrity failures node-wide "
                      f"(3 + 2 across two sessions)")
                assert node_n == 5, node_n
                raised7 = run_checks(db7b)
                for f in raised7:
                    print(f"[demo] FLAG {f['rule']} [{f['severity']}] "
                          f"{f['summary']}")
                assert any(f["rule"] == "S13"
                           and f["node_id"] == "tamper-node"
                           for f in db7b.flags_list("open")), \
                    "S13 did not fire"
                print("[demo] mode: S13 fired from DB evidence "
                      "(real client traffic alone)")
                # Both flags visible via the monitor control site
                # (the phase-4 site instance, reading the same DB).
                _, body = fetch(f"http://127.0.0.1:{monweb}/api/state")
                mstate = json.loads(body)
                shown = {f["rule"] for f in mstate["flags"]}
                assert {"S11", "S13"} <= shown, shown
                print(f"[demo] mode: monitor control site shows "
                      f"S11 and S13 (flags: {sorted(shown)})")
            finally:
                lserver.terminate()
        finally:
            lic.terminate()
        print("[demo] ALL ASSERTIONS PASSED")
        return 0
    finally:
        for proc in (webmon, server):
            if proc:
                proc.terminate()
                try:
                    proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())

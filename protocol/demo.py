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

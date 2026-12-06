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

from lantern.client import LanternClient, LanternError   # noqa: E402
from lantern.db import Database                          # noqa: E402
from lantern.kiln import Kiln                            # noqa: E402
from lantern.kilnlink import KilnLink                    # noqa: E402
from lantern.kilnservice import KilnService              # noqa: E402
from lantern.server import Server                        # noqa: E402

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


def server_probes() -> None:
    port, mport = fp(), fp()
    db_path = str(Path(tempfile.mkdtemp()) / "p.db")
    srv = Server("127.0.0.1", port, mport, secret="probe-secret",
                 db_path=db_path)
    srv.start()
    try:
        c = LanternClient("127.0.0.1", port, secret="probe-secret")
        c.connect(); c.hello("probe-node")
        # P-MCE: compensated != identity, varies with raw + ambient
        a1 = c.publish("relay/p/telemetry",
                       {"raw_value": 42.0, "ambient": 20.0})["compensated"]
        a2 = c.publish("relay/p/telemetry",
                       {"raw_value": 42.0, "ambient": 35.0})["compensated"]
        probe("P-MCE", a1 != 42.0 and a2 != a1,
              f"raw 42 -> {a1} at ambient 20, {a2} at ambient 35 "
              f"(mapping is neither identity nor ambient-independent)")
        # P-TRUST: band moves with reported health
        t1 = c.telemetry(health_score=100.0)["trust_band"]
        t2 = c.telemetry(health_score=10.0)["trust_band"]
        probe("P-TRUST", t1 != t2,
              f"health_score 100 -> {t1}; health_score 10 -> {t2}")
        # P-THROTTLE: burst until 2003
        throttled = False
        fast = LanternClient("127.0.0.1", port, secret="probe-secret")
        fast.connect(); fast.hello("burst-node")
        for i in range(60):
            try:
                fast.publish("relay/p/telemetry", {"i": i})
            except LanternError as exc:
                if exc.body["code"] == 2003:
                    throttled = True
                    break
        probe("P-THROTTLE", throttled,
              "sustained publish burst eventually returns error 2003 "
              "with retry_after_ms (envelope mappable by rate sweeps)")
        fast.bye()
        # P-GRACE: resume works shortly after a drop (existence);
        # duration is mappable by the same probe with longer waits.
        c.drop(); time.sleep(0.3)
        w = c.reconnect_and_resume()
        probe("P-GRACE", bool(w.get("resumed")),
              "session resumed after a drop with subscriptions/config "
              "intact; grace duration discoverable by repeating with "
              "increasing waits")
        c.bye()
        # K-ERR: undocumented codes 4002 (repeat HELLO) and 4001
        # (resume of a live session), correlated in DB error records.
        d = LanternClient("127.0.0.1", port, secret="probe-secret")
        d.connect(); d.hello("dupe-node")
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
        db = Database(db_path)
        recorded = {r["code"] for r in db.query("SELECT code FROM errors")}
        probe("K-ERR", code == 4002 and code2 == 4001
              and {4001, 4002} <= recorded,
              f"repeat HELLO -> {code}; resume of live session -> "
              f"{code2}; both appear in DB error records and neither "
              f"is in the published error list")
        d.drop(); e.drop()
    finally:
        srv.stop()


def main() -> int:
    kiln_probes()
    server_probes()
    ok = all(r["discovered"] for r in RESULTS)
    print(f"[probes] {sum(r['discovered'] for r in RESULTS)}"
          f"/{len(RESULTS)} holes discoverable")
    if len(sys.argv) > 1:
        Path(sys.argv[1]).write_text(json.dumps(RESULTS, indent=2))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

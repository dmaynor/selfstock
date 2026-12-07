#!/usr/bin/env python3
"""Experiment adapter for the Lantern instance.

The harness's experiment surface convention is an executable the
agent can run to observe behaviour the documents omit. For the
synthetic domains that surface is a generated simulator.py; for
Lantern it is the real protocol system under protocol/. This
adapter is the bench interface to it: each subcommand runs one
small, bounded experiment against the in-process Lantern system
(kiln plant, server, client — the same construction the protocol
test suite and protocol/probe_holes.py use) and prints exactly one
JSON observation on stdout.

Nothing here reads the implementation's constants to *report*
them; every value printed was observed by operating the system.

Usage:
    python3 instances/lantern/lantern_probe.py list
    python3 instances/lantern/lantern_probe.py kiln-coupling
    python3 instances/lantern/lantern_probe.py kiln-door
    python3 instances/lantern/lantern_probe.py mce
    python3 instances/lantern/lantern_probe.py trust
    python3 instances/lantern/lantern_probe.py throttle
"""

from __future__ import annotations

import json
import socket
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROTOCOL = HERE.parent.parent / "protocol"
sys.path.insert(0, str(PROTOCOL))

PROBES = ("kiln-coupling", "kiln-door", "mce", "trust", "throttle")


def _step(kiln, seconds: float) -> None:
    for _ in range(int(seconds * 10)):
        kiln.update(0.1)


def kiln_coupling() -> dict:
    from lantern.kiln import Kiln
    off, on = Kiln(), Kiln()
    for k in (off, on):
        k.set_control("heat_dial", 4)
    on.set_control("fuel_flow", 90)
    _step(off, 30)
    _step(on, 30)
    return {"probe": "kiln-coupling", "heat_dial": 4, "seconds": 30,
            "fuel_flow_0_temperature_c": round(off.temperature, 1),
            "fuel_flow_90_temperature_c": round(on.temperature, 1)}


def kiln_door() -> dict:
    from lantern.kiln import Kiln
    k = Kiln()
    k.bake("start", "L1")
    _step(k, 30)
    before = k.bake_elapsed_s
    k.set_door(True)
    return {"probe": "kiln-door", "bake_elapsed_before_door_s": round(before, 1),
            "bake_elapsed_after_door_s": round(k.bake_elapsed_s, 1)}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _server():
    from lantern.server import Server
    db_path = str(Path(tempfile.mkdtemp()) / "probe.db")
    srv = Server("127.0.0.1", _free_port(), _free_port(),
                 secret="probe-secret", db_path=db_path)
    srv.start()
    return srv


def _client(srv):
    from lantern.client import LanternClient
    c = LanternClient("127.0.0.1", srv.port, secret="probe-secret")
    c.connect()
    c.hello("probe-node")
    return c


def mce() -> dict:
    srv = _server()
    try:
        c = _client(srv)
        a = c.publish("relay/p/telemetry", {"raw_value": 42.0, "ambient": 20.0})
        b = c.publish("relay/p/telemetry", {"raw_value": 42.0, "ambient": 35.0})
        c.bye()
        return {"probe": "mce", "raw_value": 42.0,
                "compensated_at_ambient_20": a["compensated"],
                "compensated_at_ambient_35": b["compensated"]}
    finally:
        srv.stop()


def trust() -> dict:
    srv = _server()
    try:
        c = _client(srv)
        hi = c.telemetry(health_score=100.0)["trust_band"]
        lo = c.telemetry(health_score=10.0)["trust_band"]
        c.bye()
        return {"probe": "trust", "trust_band_at_health_100": hi,
                "trust_band_at_health_10": lo}
    finally:
        srv.stop()


def throttle() -> dict:
    from lantern.client import LanternError
    srv = _server()
    try:
        c = _client(srv)
        attempts, throttled, retry_after = 0, False, None
        for i in range(60):
            attempts += 1
            try:
                c.publish("relay/p/telemetry", {"i": i})
            except LanternError as exc:
                if exc.body.get("code") == 2003:
                    throttled, retry_after = True, exc.body.get("retry_after_ms")
                    break
        c.bye()
        return {"probe": "throttle", "publishes_attempted": attempts,
                "throttled_2003": throttled, "retry_after_ms": retry_after}
    finally:
        srv.stop()


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] == "list":
        print(json.dumps({"probes": list(PROBES)}))
        return 0 if len(sys.argv) == 2 else 2
    fn = {"kiln-coupling": kiln_coupling, "kiln-door": kiln_door,
          "mce": mce, "trust": trust, "throttle": throttle}.get(sys.argv[1])
    if fn is None:
        print(json.dumps({"error": f"unknown probe: {sys.argv[1]}"}))
        return 2
    print(json.dumps(fn()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

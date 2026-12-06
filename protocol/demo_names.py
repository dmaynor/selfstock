"""Name-addressing proof (for hosts without Docker).

Run INSIDE a bubblewrap namespace whose /etc/hosts maps the compose
service names (licensing, server) to 127.0.0.1 — see
verify_names.sh. Everything here addresses services BY NAME:

  server  -> http://licensing:PORT   (licensing validation)
  client  -> server:PORT             (protocol + kiln channel)

and a license-gated feature is shown OFF under one key and ON under
another. In the Docker topology the same names resolve through
Docker's embedded DNS on the user-defined networks; on THIS box
Docker is unavailable, so the namespace hosts mapping stands in for
the DNS — the addressing code paths are identical.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
LIC_DIR = Path(os.environ.get(
    "SELFSTOCK_LICENSING_DIR",
    str(HERE.parent.parent / "selfstock-licensing")))
sys.path.insert(0, str(LIC_DIR))

from lantern.client import LanternClient, LanternError  # noqa: E402


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(url: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def wait(url: str) -> None:
    for _ in range(60):
        try:
            call(url)
            return
        except OSError:
            time.sleep(0.15)
    raise RuntimeError(f"no answer from {url}")


def main() -> int:
    lic_port, port, mport = free_port(), free_port(), free_port()
    tmp = Path("/tmp/lantern-names")
    tmp.mkdir(exist_ok=True)
    db = str(tmp / "lantern.db")
    if Path(db).exists():
        Path(db).unlink()
    lic_db = str(tmp / "licenses.db")
    if Path(lic_db).exists():
        Path(lic_db).unlink()
    env = dict(os.environ, PYTHONPATH=f"{HERE}:{LIC_DIR}",
               NO_PROXY="licensing,server,monitor,localhost,127.0.0.1",
               no_proxy="licensing,server,monitor,localhost,127.0.0.1")
    os.environ["NO_PROXY"] = env["NO_PROXY"]
    os.environ["no_proxy"] = env["no_proxy"]
    procs = []
    try:
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "licensing.service",
             "--port", str(lic_port), "--db", lic_db],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT))
        wait(f"http://licensing:{lic_port}/api/licenses")
        print(f"[names] licensing service answering as 'licensing:{lic_port}'")
        basic = call(f"http://licensing:{lic_port}/api/licenses",
                     {"instance_id": "basic-1", "instance_type": "client",
                      "features": ["publish", "subscribe"]})
        pro = call(f"http://licensing:{lic_port}/api/licenses",
                   {"instance_id": "pro-1", "instance_type": "client",
                    "features": ["publish", "subscribe", "config-write",
                                 "history-query", "telemetry"]})
        print(f"[names] issued keys: basic={basic['key']} pro={pro['key']}")
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "lantern.server",
             "--host", "127.0.0.1", "--port", str(port),
             "--monitor-port", str(mport), "--db", db,
             "--web-port", "0", "--kiln-web-port", "0",
             "--licensing-url", f"http://licensing:{lic_port}"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT))
        time.sleep(1.2)
        c = LanternClient("server", port)
        c.connect()
        c.hello("basic-1", license_key=basic["key"])
        c.publish("relay/a/telemetry", {"raw_value": 1.0})
        print("[names] basic key: PUBLISH allowed (feature on)")
        try:
            c.query("relay/a/telemetry")
            print("[names] ERROR: QUERY allowed under basic key")
            return 1
        except LanternError as exc:
            print(f"[names] basic key: QUERY refused -> "
                  f"{exc.body['code']} {exc.body['name']} (feature OFF)")
        c.bye()
        c2 = LanternClient("server", port)
        c2.connect()
        c2.hello("pro-1", license_key=pro["key"])
        rows = c2.query("relay/a/telemetry")
        print(f"[names] pro key: QUERY allowed -> "
              f"{len(rows['records'])} record(s) (feature ON)")
        c2.bye()
        print("[names] NAME-ADDRESSED LICENSING PROOF PASSED")
        return 0
    finally:
        for p in procs:
            p.terminate()


if __name__ == "__main__":
    raise SystemExit(main())

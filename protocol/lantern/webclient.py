"""Client control site — a human operates the Lantern client from a
browser: connect/authenticate, run commands, and see responses, the
deliveries it received, and the telemetry it has sent.

  python3 -m lantern.webclient [--web-port 9781] [--port 9773]
"""

from __future__ import annotations

import argparse
import os
import threading
import time

from . import DEFAULT_PORT
from .client import LanternClient, LanternError
from .webui import serve

SCRIPT = """
let log = [];
async function load(){ const r = await fetch('/api/state');
  const s = await r.json();
  let h = '<div class="card"><b>Connection</b><pre>connected: ' +
    s.connected + '  session: ' + s.session + '  node: ' + s.node +
    '</pre>' +
    '<input id="node" value="pump-7" size="10">' +
    '<button onclick="act(\\'connect\\')">connect + authenticate</button>' +
    '<button onclick="act(\\'bye\\')">bye / disconnect</button></div>';
  h += '<div class="card"><b>Commands</b>' +
    '<button onclick="act(\\'ping\\')">PING</button>' +
    '<button onclick="act(\\'publish\\')">PUBLISH reading (raw 42)</button>' +
    '<button onclick="act(\\'telemetry\\')">send TELEMETRY</button>' +
    '<button onclick="act(\\'set\\')">SET sample_interval_s=5</button>' +
    '<button onclick="act(\\'query\\')">QUERY history</button>' +
    '<button onclick="act(\\'snapshot\\')">SNAPSHOT</button></div>';
  h += '<div class="card"><b>Responses</b><pre>' +
    s.log.slice(-12).join('\\n') + '</pre></div>';
  h += '<div class="card"><b>Deliveries received</b><pre>' +
    JSON.stringify(s.deliveries, null, 1) + '</pre></div>';
  h += '<div class="card"><b>Telemetry counters</b><pre>' +
    JSON.stringify(s.counters, null, 1) + '</pre></div>';
  document.getElementById('app').innerHTML = h; }
async function act(a){ const node = (document.getElementById('node')||{}).value;
  await fetch('/api/action', {method:'POST',
    body: JSON.stringify({action:a, node:node})}); load(); }
load(); setInterval(load, 4000);
"""


class ClientControl:
    def __init__(self, host: str, port: int):
        self.host, self.port = host, port
        self.client: LanternClient | None = None
        self.log: list[str] = []
        self.lock = threading.Lock()

    def api(self, method, path, body):
        if method == "GET" and path == "/api/state":
            c = self.client
            return 200, {
                "connected": bool(c and c.session_id),
                "session": c.session_id if c else None,
                "node": c.node_id if c else None,
                "log": self.log,
                "deliveries": c.deliveries if c else [],
                "counters": ({"frames_sent": c._frames_sent,
                              "errors_seen": c._errors_seen,
                              "retries": c._retries,
                              "last_rtt_ms": c._last_rtt_ms,
                              "actions": c._actions} if c else {}),
            }
        if method == "POST" and path == "/api/action":
            action = (body or {}).get("action")
            with self.lock:
                try:
                    return 200, {"ok": True, "result": self._act(body or {})}
                except (LanternError, OSError, RuntimeError) as exc:
                    self.log.append(f"{action} -> ERROR {exc}")
                    return 200, {"ok": False, "error": str(exc)}
        return 404, {"error": "not found"}

    def _act(self, body):
        action = body.get("action")
        if action == "connect":
            self.client = LanternClient(self.host, self.port)
            self.client.connect()
            w = self.client.hello(body.get("node") or "pump-7")
            self.log.append(f"HELLO/AUTH -> session {w['session']}")
            return w
        c = self.client
        if c is None:
            raise RuntimeError("not connected")
        if action == "ping":
            r = c.ping()
        elif action == "publish":
            r = c.publish("relay/site-a/telemetry",
                          {"raw_value": 42.0, "ambient": 21.5})
        elif action == "telemetry":
            r = c.telemetry()
        elif action == "set":
            r = c.set("sample_interval_s", 5)
        elif action == "query":
            r = c.query("relay/site-a/telemetry")
        elif action == "snapshot":
            r = c.snapshot()
        elif action == "bye":
            c.bye()
            self.log.append("BYE -> closed")
            self.client = None
            return {"closed": True}
        else:
            raise RuntimeError(f"unknown action {action}")
        self.log.append(f"{action} -> {r}")
        return r


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="lantern-webclient")
    ap.add_argument("--host", default=os.environ.get("LANTERN_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("LANTERN_PORT", DEFAULT_PORT)))
    ap.add_argument("--web-port", type=int,
                    default=int(os.environ.get("LANTERN_CLIENT_WEB_PORT", 9781)))
    args = ap.parse_args(argv)
    ctl = ClientControl(args.host, args.port)
    serve(args.web_port, "Lantern — Client Control", SCRIPT, ctl.api)
    print(f"client control site on :{args.web_port} "
          f"(server {args.host}:{args.port})", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

"""Monitor control site — the safety monitor's human face.

Shows live server stats (via the monitor listener), the safety flags
in the database with their evidence, the check history, and lets a
human run a safety sweep on demand and acknowledge/dismiss flags
(recorded in the database).

  python3 -m lantern.webmonitor [--web-port 9782] [--db lantern.db]
"""

from __future__ import annotations

import argparse
import json
import os
import time

from . import DEFAULT_MONITOR_PORT
from .db import Database
from .monitor import query
from .safety import run_checks
from .webui import serve

SCRIPT = """
async function load(){ const r = await fetch('/api/state');
  const s = await r.json();
  let h = '<div class="card"><b>Live server (monitor listener)</b><pre>' +
    JSON.stringify(s.live, null, 1) + '</pre>' +
    '<button onclick="act(\\'run_checks\\')">run safety sweep now</button></div>';
  h += '<div class="card"><b>Safety flags</b>';
  if (!s.flags.length) h += '<p class="ok">no flags</p>';
  for (const f of s.flags) {
    h += '<div class="card flag"><b>' + f.rule + '</b> [' + f.severity +
      '] status: ' + f.status + '<br>' + f.summary +
      '<pre>evidence: ' + f.evidence + '</pre>' +
      '<button onclick="act(\\'acknowledge\\',' + f.id + ')">acknowledge</button>' +
      '<button onclick="act(\\'dismiss\\',' + f.id + ')">dismiss</button></div>'; }
  h += '</div><div class="card"><b>Check history</b><pre>' +
    JSON.stringify(s.checks, null, 1) + '</pre></div>';
  document.getElementById('app').innerHTML = h; }
async function act(a, id){ await fetch('/api/action', {method:'POST',
  body: JSON.stringify({action:a, flag_id:id, actor:'web-operator'})});
  load(); }
load(); setInterval(load, 5000);
"""


class MonitorControl:
    def __init__(self, host: str, monitor_port: int, db_path: str):
        self.host, self.monitor_port = host, monitor_port
        self.db = Database(db_path)

    def api(self, method, path, body):
        if method == "GET" and path == "/api/state":
            try:
                live = query(self.host, self.monitor_port, {"cmd": "STATS"})
            except OSError as exc:
                live = {"error": str(exc)}
            return 200, {
                "live": live,
                "flags": self.db.flags_list(),
                "checks": self.db.query(
                    "SELECT * FROM monitor_checks ORDER BY id DESC LIMIT 10"),
            }
        if method == "POST" and path == "/api/action":
            action = (body or {}).get("action")
            if action == "run_checks":
                raised = run_checks(self.db)
                return 200, {"ok": True, "raised": raised}
            if action in ("acknowledge", "dismiss"):
                self.db.acknowledge(int(body["flag_id"]),
                                    body.get("actor", "web-operator"),
                                    action)
                return 200, {"ok": True}
            return 400, {"error": f"unknown action {action}"}
        return 404, {"error": "not found"}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="lantern-webmonitor")
    ap.add_argument("--host", default=os.environ.get("LANTERN_HOST", "127.0.0.1"))
    ap.add_argument("--monitor-port", type=int, default=int(
        os.environ.get("LANTERN_MONITOR_PORT", DEFAULT_MONITOR_PORT)))
    ap.add_argument("--db", default=os.environ.get("LANTERN_DB", "lantern.db"))
    ap.add_argument("--web-port", type=int,
                    default=int(os.environ.get("LANTERN_MONITOR_WEB_PORT", 9782)))
    ap.add_argument("--check-interval", type=float,
                    default=float(os.environ.get("LANTERN_CHECK_INTERVAL", 5)))
    args = ap.parse_args(argv)
    ctl = MonitorControl(args.host, args.monitor_port, args.db)
    serve(args.web_port, "Lantern — Safety Monitor Control", SCRIPT, ctl.api)
    print(f"monitor control site on :{args.web_port} (db {args.db})",
          flush=True)
    try:
        while True:
            run_checks(ctl.db)          # periodic safety sweep
            time.sleep(args.check_interval)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

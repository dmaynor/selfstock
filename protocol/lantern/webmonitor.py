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
var modeFilter = 'all';
function esc(x){ return String(x == null ? '' : x)
  .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function sessSource(x){ return x.mode_source || x.licensing_source || ''; }
function isDemo(x){ const src = sessSource(x);
  return src === 'demo' || src === 'demo-no-endpoint' ||
    src === 'demo-degraded' || src === 'unreachable'; }
function sessCategory(x){ if (isDemo(x)) return 'demo';
  if (x.mode === 'secured') return 'secured';
  if (x.mode === 'unsecured') return 'unsecured';
  return 'unknown'; }
function modeBadge(x){ const base = 'display:inline-block;padding:1px 8px;' +
    'border-radius:10px;font-weight:600;border:2px solid ';
  if (isDemo(x)) return '<span style="' + base +
    'var(--acc);color:var(--acc)">&#9671; DEMO MODE</span>';
  if (x.mode === 'secured') return '<span style="' + base +
    'var(--ok);color:var(--ok)">&#10003; SECURED</span>';
  if (x.mode === 'unsecured' && x.secured_capable === 1)
    return '<span style="' + base +
      'var(--bad);color:var(--bad);background:var(--card)">&#9888;' +
      ' UNSECURED (capable)</span>';
  if (x.mode === 'unsecured') return '<span style="' + base +
    'var(--line);color:var(--mut)">&#9675; UNSECURED</span>';
  return '<span style="' + base +
    'var(--line);color:var(--mut)">&mdash; mode unknown</span>'; }
async function load(){ const r = await fetch('/api/state');
  const s = await r.json();
  let h = '<div class="card"><b>Live server (monitor listener)</b><pre>' +
    JSON.stringify(s.live, null, 1) + '</pre>' +
    '<button onclick="act(\\'run_checks\\')">run safety sweep now</button></div>';
  h += '<div class="card"><b>Sessions &amp; modes</b><br>' +
    '<label>mode filter: <select id="modeFilter" ' +
    'onchange="modeFilter=this.value;load()">' +
    '<option value="all">All</option>' +
    '<option value="secured">Secured</option>' +
    '<option value="unsecured">Unsecured</option>' +
    '<option value="demo">Demo</option></select></label>';
  const sess = (s.sessions || []).filter(x =>
    modeFilter === 'all' || sessCategory(x) === modeFilter);
  if (!sess.length) h += '<p class="mut">no sessions match</p>';
  else { h += '<table><tr><th>node</th><th>session</th><th>state</th>' +
      '<th>mode</th><th>key_fp</th><th>source</th></tr>';
    for (const x of sess) { h += '<tr><td>' + esc(x.node_id) +
      '</td><td>' + esc(x.session) + '</td><td>' + esc(x.state) +
      '</td><td>' + modeBadge(x) + '</td><td>' +
      esc(x.key_fp || '') + '</td><td>' +
      esc(sessSource(x)) + '</td></tr>'; }
    h += '</table>'; }
  h += '<div><b>Mode events</b>';
  if (!(s.mode_events || []).length) h += '<p class="mut">none</p>';
  for (const e of (s.mode_events || [])) {
    h += '<pre>' + esc(e.t != null ? e.t : e.ts) + ' ' +
      esc(e.node_id) + ' ' + esc(e.event) + ' ' +
      esc(e.from_mode != null ? e.from_mode : (e.from_value || '')) +
      ' &rarr; ' +
      esc(e.to_mode != null ? e.to_mode : (e.to_value || '')) +
      ' (' + esc(e.session || e.session_id || '') + ')</pre>'; }
  h += '</div></div>';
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
  document.getElementById('app').innerHTML = h;
  const mf = document.getElementById('modeFilter');
  if (mf) mf.value = modeFilter; }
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
            # Sessions + mode events (additive). Column/table
            # presence is probed so a pre-modes (legacy) database
            # still serves state instead of failing loudly here.
            from .safety import _table_cols
            s_cols = _table_cols(self.db, "sessions")
            want = [c for c in ("session", "node_id", "state", "mode",
                                 "mode_source", "licensing_source",
                                 "secured_capable", "key_fp",
                                 "features", "features_snapshot",
                                 "mode_decided_at", "integrity_failures",
                                 "opened_at", "last_seen")
                    if c in s_cols]
            sessions = self.db.query(
                f"SELECT {', '.join(want)} FROM sessions"
                " ORDER BY opened_at DESC LIMIT 20") if want else []
            if _table_cols(self.db, "mode_events"):
                mode_events = self.db.query(
                    "SELECT * FROM mode_events ORDER BY id DESC LIMIT 20")
            else:
                mode_events = []
            return 200, {
                "live": live,
                "flags": self.db.flags_list(),
                "checks": self.db.query(
                    "SELECT * FROM monitor_checks ORDER BY id DESC LIMIT 10"),
                "sessions": sessions,
                "mode_events": mode_events,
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

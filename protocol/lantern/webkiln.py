"""Kiln site — the human web view of the kiln itself.

Live state: temperature readout, bake elapsed time, control
positions, door and bake status; operator controls for the same.
Light/dark themed like every Lantern control site.

  python3 -m lantern.webkiln  (inside the server process it is
  started by lantern.server on LANTERN_KILN_WEB_PORT, default 9783)
"""

from __future__ import annotations

from .webui import serve

SCRIPT = """
async function load(){ const r = await fetch('/api/state');
  const s = await r.json();
  let h = '<div class="card"><b>Kiln — live state</b>' +
    '<p style="font-size:32px;margin:8px 0">' + s.temperature_c +
    ' &deg;C</p>' +
    '<p>bake elapsed: <b>' + Math.floor(s.bake_elapsed_s / 60) + 'm ' +
    Math.floor(s.bake_elapsed_s % 60) + 's</b> &nbsp; bake active: ' +
    s.bake_active + ' &nbsp; load: ' + (s.load_id || '-') + '</p>' +
    '<p>heat dial: ' + s.heat_dial + ' &nbsp; fuel flow: ' +
    s.fuel_flow + '% &nbsp; door: ' +
    (s.door_open ? '<span class="bad">OPEN</span>'
                 : '<span class="ok">closed</span>') + '</p></div>';
  h += '<div class="card"><b>Controls</b>' +
    'dial <input id="dial" type="number" min="0" max="10" step="0.5" value="' +
    s.heat_dial + '"> <button onclick="act(\\'dial\\')">set dial</button><br>' +
    'fuel <input id="fuel" type="number" min="0" max="100" step="5" value="' +
    s.fuel_flow + '"> <button onclick="act(\\'fuel\\')">set fuel flow</button><br>' +
    '<button onclick="act(\\'door_open\\')">open door</button>' +
    '<button onclick="act(\\'door_close\\')">close door</button>' +
    '<button onclick="act(\\'bake_start\\')">start bake</button>' +
    '<button onclick="act(\\'bake_stop\\')">stop bake</button></div>';
  document.getElementById('app').innerHTML = h; }
async function act(a){ const body = {action:a,
  dial:(document.getElementById('dial')||{}).value,
  fuel:(document.getElementById('fuel')||{}).value};
  await fetch('/api/action', {method:'POST', body: JSON.stringify(body)});
  load(); }
load(); setInterval(load, 1500);
"""


def serve_kiln_site(kiln, port: int, record=None):
    """record(event, detail) — optional callback for control actions."""
    def api(method, path, body):
        if method == "GET" and path == "/api/state":
            return 200, kiln.snapshot()
        if method == "POST" and path == "/api/action":
            action = (body or {}).get("action")
            try:
                if action == "dial":
                    kiln.set_control("heat_dial", float(body["dial"]))
                elif action == "fuel":
                    kiln.set_control("fuel_flow", float(body["fuel"]))
                elif action == "door_open":
                    info = kiln.set_door(True)
                    if record and "bake_elapsed_before" in info:
                        record("door_open_mid_bake",
                               {"bake_elapsed_before":
                                round(info["bake_elapsed_before"], 1)})
                elif action == "door_close":
                    kiln.set_door(False)
                elif action == "bake_start":
                    kiln.bake("start", "web-load")
                elif action == "bake_stop":
                    kiln.bake("stop")
                else:
                    return 400, {"error": f"unknown action {action}"}
            except (ValueError, KeyError) as exc:
                return 400, {"error": str(exc)}
            return 200, {"ok": True, "state": kiln.snapshot()}
        return 404, {"error": "not found"}

    return serve(port, "Lantern — Kiln", SCRIPT, api)

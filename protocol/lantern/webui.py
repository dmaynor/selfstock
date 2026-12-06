"""Shared plumbing for the Lantern control sites.

Every component ships a human-facing control site (a small web UI).
Standing rule for these UIs: light AND dark themes, a visible toggle,
and the operating-system preference as the default — implemented in
the page template below, shared by all three sites.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
:root {{ --bg:#ffffff; --fg:#1a1d21; --mut:#5b6470; --card:#f2f4f7;
        --line:#d7dce2; --acc:#0b5fff; --bad:#c22727; --ok:#137a3f;
        --mode-sec:#137a3f; --mode-unsec:#8a5a00;
        --mode-sec-bg:#e3f2e8; --mode-unsec-bg:#fdf3d7; }}
html[data-theme="dark"] {{ --bg:#121519; --fg:#e8ebef; --mut:#9aa4b0;
        --card:#1b2027; --line:#30363f; --acc:#6ea8ff; --bad:#ff7a72;
        --ok:#4cc38a; --mode-sec:#4cc38a; --mode-unsec:#e3b341;
        --mode-sec-bg:#173325; --mode-unsec-bg:#38300f; }}
body {{ background:var(--bg); color:var(--fg); margin:0;
       font:14px/1.5 system-ui, sans-serif; }}
header {{ display:flex; justify-content:space-between; align-items:center;
         padding:12px 16px; border-bottom:1px solid var(--line); }}
main {{ padding:16px; max-width:960px; margin:0 auto; }}
.card {{ background:var(--card); border:1px solid var(--line);
        border-radius:8px; padding:12px; margin:12px 0; }}
button {{ background:var(--acc); color:#fff; border:0; border-radius:6px;
         padding:6px 12px; cursor:pointer; margin:2px; }}
button.ghost {{ background:transparent; color:var(--fg);
               border:1px solid var(--line); }}
pre {{ white-space:pre-wrap; word-break:break-word; }}
.flag {{ border-left:4px solid var(--bad); }}
.ok {{ color:var(--ok); }} .bad {{ color:var(--bad); }}
.mut {{ color:var(--mut); }}
.mode-badge {{ display:inline-block; padding:1px 8px; border-radius:10px;
  font-weight:600; font-size:12px; letter-spacing:.02em; white-space:nowrap; }}
.mode-secured {{ color:var(--mode-sec); background:var(--mode-sec-bg);
  border:1.5px solid var(--mode-sec); }}
.mode-unsecured {{ color:var(--mode-unsec); background:var(--mode-unsec-bg);
  border:1.5px dashed var(--mode-unsec); }}
.mode-demo, .mode-unknown {{ color:var(--mut); background:transparent;
  border:1.5px dotted var(--line); }}
.mode-banner {{ border-radius:8px; padding:12px; margin:12px 0;
  font-size:15px; }}
.mode-banner .mode-line {{ font-size:13px; font-weight:400; }}
.mode-error {{ border-left:4px solid var(--bad); }}
</style></head><body>
<header><strong>{title}</strong>
<button class="ghost" id="themeBtn" onclick="toggleTheme()">&#9684; theme</button>
</header><main id="app">loading...</main>
<script>
function applyTheme(t){{ document.documentElement.dataset.theme = t;
  try{{ localStorage.setItem("lantern-theme", t); }}catch(e){{}} }}
function toggleTheme(){{ applyTheme(
  document.documentElement.dataset.theme === "dark" ? "light" : "dark"); }}
(function(){{ var saved = null;
  try{{ saved = localStorage.getItem("lantern-theme"); }}catch(e){{}}
  applyTheme(saved || (window.matchMedia &&
    window.matchMedia("(prefers-color-scheme: dark)").matches
    ? "dark" : "light")); }})();
/* Mode vocabulary shared by every control site: SECURED / UNSECURED /
   DEMO MODE, always word + glyph + colour + border style — never
   colour alone. Copy uses integrity/authentication language (what
   secured mode actually provides); secured is never "encrypted". */
const MODE_META = {{
  secured:   {{cls:'mode-secured',   badge:'🔒 SECURED',
               aria:'Mode: Secured'}},
  unsecured: {{cls:'mode-unsecured', badge:'🔓 UNSECURED',
               aria:'Mode: Unsecured'}},
  demo:      {{cls:'mode-demo',      badge:'◐ DEMO MODE',
               aria:'Mode: Demo'}},
  unknown:   {{cls:'mode-unknown',   badge:'? MODE NOT KNOWN',
               aria:'Mode: not known'}}}};
function modeMeta(mode){{ return MODE_META[mode] || MODE_META.unknown; }}
function modeBadge(mode){{ const m = modeMeta(mode);
  return '<span class="mode-badge ' + m.cls + '" aria-label="' + m.aria +
    '">' + m.badge + '</span>'; }}
function modeBanner(mode, provenance){{ const m = modeMeta(mode);
  let line;
  if (mode === 'secured') line = 'This session is protected: every ' +
    'message is integrity-checked and the peer is continuously ' +
    'authenticated \u2014 tampering, forgery and replay are detected. ' +
    'Messages are not encrypted; anyone who can observe the ' +
    'connection can read them.';
  else if (mode === 'unsecured') line = 'This session has no ' +
    'integrity layer: messages carry no integrity tag, so tampering ' +
    'or forgery would not be detected. Use this mode only where ' +
    'that is intended.';
  else if (mode === 'demo') line = 'No licensing service is in use, ' +
    'so no key was validated and no integrity layer is in place. ' +
    'This is not Secured Mode.';
  else line = 'Connect with a license key and this panel will show ' +
    'the mode the key gives this session.';
  let h = '<div class="card mode-banner ' + m.cls + '" role="status" ' +
    'aria-live="polite"><b>' + m.badge + (mode === 'secured' ||
    mode === 'unsecured' ? ' MODE' : '') + '</b>' +
    '<div class="mode-line">' + line + '</div>';
  if (provenance) h += '<div class="mode-line mut">' + provenance +
    '</div>';
  return h + '</div>'; }}
function preserveForm(fn){{ const v = {{}}, ae = document.activeElement;
  document.querySelectorAll('#app input, #app select').forEach(el => {{
    if (el.id) v[el.id] = el.type === 'checkbox' ? el.checked : el.value; }});
  const fid = ae && ae.id; fn();
  document.querySelectorAll('#app input, #app select').forEach(el => {{
    if (el.id in v) {{ if (el.type === 'checkbox') el.checked = v[el.id];
                      else el.value = v[el.id]; }} }});
  if (fid) {{ const el = document.getElementById(fid);
    if (el) el.focus({{preventScroll:true}}); }} }}
{script}
</script></body></html>"""


def mask_key(key):
    """Masked form of a license key for display: SSK-••••••AB12
    (last 4 characters only). Full keys are never rendered by any
    control site other than the licensing site that issued them."""
    if not key:
        return None
    return "SSK-••••••" + key[-4:] if len(key) > 4 else "SSK-••••••"


def serve(port: int, title: str, script: str, api) -> ThreadingHTTPServer:
    """Start a control site. api(method, path, body) -> (status, obj)."""
    page = PAGE.format(title=title, script=script).encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keep stdout clean
            pass

        def _send(self, status, data, ctype="application/json"):
            body = data if isinstance(data, bytes) else \
                json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, page, "text/html; charset=utf-8")
            else:
                status, obj = api("GET", self.path, None)
                self._send(status, obj)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            raw = self.rfile.read(n) if n else b"{}"
            try:
                body = json.loads(raw.decode())
            except (UnicodeDecodeError, json.JSONDecodeError):
                body = {}
            status, obj = api("POST", self.path, body)
            self._send(status, obj)

    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


# ---------------------------------------------------------------- server site
def serve_server_site(server, port: int) -> ThreadingHTTPServer:
    """Control site for the server component (started by server main)."""
    script = """
function sessMode(x){ if (x.mode_source && x.mode_source.indexOf('demo') === 0)
    return 'demo'; return x.mode || 'unknown'; }
async function load(){ const r = await fetch('/api/state');
  const s = await r.json();
  let h = '<div class="card"><b>Server status</b><pre>' +
    JSON.stringify(s.stats, null, 2) + '</pre></div>';
  if (s.mode_counts) h += '<div class="card"><b>Session modes</b> ' +
    '(observe-only: mode is set by the license key at sign-in; ' +
    'there is no control here to force a mode)<pre>' +
    JSON.stringify(s.mode_counts, null, 2) + '</pre></div>';
  h += '<div class="card"><b>Sessions</b>';
  for (const x of s.sessions) { h += '<div>' + modeBadge(sessMode(x)) +
    ' <span class="mut">source: ' + (x.mode_source || '') +
    ' &middot; key_fp: ' + (x.key_fp || 'none') +
    ' &middot; integrity failures: ' + (x.integrity_failures || 0) +
    '</span></div><pre>' + JSON.stringify(x) +
    '</pre><button onclick="act(\\'close_session\\',\\'' + x.session +
    '\\')">terminate session</button>'; }
  h += '</div><div class="card"><b>Actions</b>' +
    '<button onclick="act(\\'clear_history\\')">clear history</button></div>';
  preserveForm(() => { document.getElementById('app').innerHTML = h; }); }
async function act(a, session){ await fetch('/api/action', {method:'POST',
  body: JSON.stringify({action:a, session:session})}); load(); }
load(); setInterval(load, 3000);
"""

    def api(method, path, body):
        if method == "GET" and path == "/api/state":
            # Server.state_snapshot() is the single source for the
            # control site: per-session mode, mode_source, key_fp
            # (the masked fingerprint -- the raw key is never
            # exposed) and integrity_failures, plus mode counts.
            return 200, server.state_snapshot()
        if method == "POST" and path == "/api/action":
            action = (body or {}).get("action")
            if action == "clear_history":
                with server.lock:
                    server.history.clear()
                return 200, {"ok": True}
            if action == "close_session":
                sid = (body or {}).get("session")
                with server.lock:
                    sess = server.sessions.pop(sid, None)
                if sess:
                    try:
                        sess.conn.close()
                    except OSError:
                        pass
                    if server.db:
                        server.db.session_upsert(sid, sess.node_id, "CLOSED")
                return 200, {"ok": bool(sess)}
            return 400, {"error": f"unknown action {action}"}
        return 404, {"error": "not found"}

    return serve(port, "Lantern — Server Control", script, api)

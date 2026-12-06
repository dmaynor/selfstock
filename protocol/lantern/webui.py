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
        --line:#d7dce2; --acc:#0b5fff; --bad:#c22727; --ok:#137a3f; }}
html[data-theme="dark"] {{ --bg:#121519; --fg:#e8ebef; --mut:#9aa4b0;
        --card:#1b2027; --line:#30363f; --acc:#6ea8ff; --bad:#ff7a72;
        --ok:#4cc38a; }}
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
{script}
</script></body></html>"""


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
async function load(){ const r = await fetch('/api/state');
  const s = await r.json();
  let h = '<div class="card"><b>Server status</b><pre>' +
    JSON.stringify(s.stats, null, 2) + '</pre></div>';
  h += '<div class="card"><b>Sessions</b>';
  for (const x of s.sessions) { h += '<pre>' + JSON.stringify(x) +
    '</pre><button onclick="act(\\'close_session\\',\\'' + x.session +
    '\\')">terminate session</button>'; }
  h += '</div><div class="card"><b>Actions</b>' +
    '<button onclick="act(\\'clear_history\\')">clear history</button></div>';
  document.getElementById('app').innerHTML = h; }
async function act(a, session){ await fetch('/api/action', {method:'POST',
  body: JSON.stringify({action:a, session:session})}); load(); }
load(); setInterval(load, 3000);
"""

    def api(method, path, body):
        if method == "GET" and path == "/api/state":
            with server.lock:
                sessions = [{"session": s.id, "node_id": s.node_id,
                             "state": s.state,
                             "detached": s.detached_at is not None,
                             "config": s.config,
                             "subscriptions": sorted(s.subscriptions),
                             "next_seq": s.expected_seq}
                            for s in server.sessions.values()]
                stats = dict(server.stats)
            return 200, {"stats": stats, "sessions": sessions,
                         "history_records": len(server.history)}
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

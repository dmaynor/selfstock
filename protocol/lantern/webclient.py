"""Client control site — a human operates the Lantern client from a
browser: connect/authenticate, run commands, and see responses, the
deliveries it received, and the telemetry it has sent.

The session's operating mode (SECURED / UNSECURED, decided by the
license key — see docs/modes-plan.md) is shown as a persistent banner,
the first element of every render. The license key is entered in a
password field; its value is never exposed via /api/state or the log
(only a boolean `key_supplied` and the masked form).

  python3 -m lantern.webclient [--web-port 9781] [--port 9773]
"""

from __future__ import annotations

import argparse
import os
import threading
import time

from . import DEFAULT_PORT
from .client import (LanternClient, LanternError, LanternIntegrityError,
                     LanternModeError)
from .webui import mask_key, serve

SCRIPT = """
let clearKey = false;
async function load(){ const r = await fetch('/api/state');
  const s = await r.json();
  const dispMode = (s.mode_source === 'demo-no-endpoint' ||
    s.mode_source === 'demo-degraded') ? 'demo' : (s.mode || 'unknown');
  let prov = s.session ? ('session ' + s.session) : 'not connected';
  prov += s.key_masked ? (' \\u00b7 key ' + s.key_masked) : ' \\u00b7 no key presented';
  let h = modeBanner(dispMode, prov);
  if (s.mode_error) {
    h += '<div class="card mode-error" role="alert"><b>MODE ERROR</b>' +
      '<div>' + s.mode_error + '</div>' +
      '<div class="mut">Session closed; no commands were sent on it. ' +
      'Check the key, or set Expected mode to Auto, then connect ' +
      'again.</div></div>';
  }
  const cmdDisabled = (!s.connected || s.mode_error) ? ' disabled' : '';
  h += '<div class="card"><b>Connection</b><pre>connected: ' +
    s.connected + '  session: ' + s.session + '  node: ' + s.node +
    '  mode: ' + (s.mode || 'unknown') + '</pre>' +
    '<label for="node">Node</label> ' +
    '<input id="node" value="pump-7" size="10"> ' +
    '<label for="key">License key</label> ' +
    '<input id="key" type="password" autocomplete="off" ' +
    'placeholder="SSK-\\u2026" size="18"> ' +
    '<label for="expect">Expected mode</label> ' +
    '<select id="expect">' +
    '<option value="any">Auto</option>' +
    '<option value="secured">Secured</option>' +
    '<option value="unsecured">Unsecured</option></select>' +
    '<div class="mut">Leave the key blank to connect without a key. ' +
    'Mode follows the key: switching keys starts a new session.</div>' +
    '<button onclick="act(\\'connect\\')"' +
    (s.connected ? ' disabled' : '') +
    '>connect + authenticate</button>' +
    '<button onclick="act(\\'switch\\')"' +
    (s.connected ? '' : ' disabled') +
    '>disconnect &amp; switch key</button>' +
    '<button onclick="act(\\'bye\\')">bye / disconnect</button></div>';
  h += '<div class="card"><b>Commands</b>' +
    '<button onclick="act(\\'ping\\')"' + cmdDisabled + '>PING</button>' +
    '<button onclick="act(\\'publish\\')"' + cmdDisabled +
    '>PUBLISH reading (raw 42)</button>' +
    '<button onclick="act(\\'telemetry\\')"' + cmdDisabled +
    '>send TELEMETRY</button>' +
    '<button onclick="act(\\'set\\')"' + cmdDisabled +
    '>SET sample_interval_s=5</button>' +
    '<button onclick="act(\\'query\\')"' + cmdDisabled +
    '>QUERY history</button>' +
    '<button onclick="act(\\'snapshot\\')"' + cmdDisabled +
    '>SNAPSHOT</button></div>';
  h += '<div class="card"><b>Responses</b><pre>' +
    s.log.slice(-12).join('\\n') + '</pre></div>';
  h += '<div class="card"><b>Deliveries received</b><pre>' +
    JSON.stringify(s.deliveries, null, 1) + '</pre></div>';
  h += '<div class="card"><b>Telemetry counters</b><pre>' +
    JSON.stringify(s.counters, null, 1) + '</pre></div>';
  h += '<div class="card"><b>Integrity counters</b><pre>' +
    JSON.stringify(s.integrity, null, 1) + '</pre></div>';
  preserveForm(() => { document.getElementById('app').innerHTML = h; });
  const exp = document.getElementById('expect');
  if (exp && !document.activeElement.isSameNode(exp))
    exp.value = s.expected_mode || 'any';
  if (clearKey) { const k = document.getElementById('key');
    if (k) k.value = ''; clearKey = false; } }
async function act(a){ const node = (document.getElementById('node')||{}).value;
  const body = {action:a, node:node};
  if (a === 'connect' || a === 'switch') {
    body.license_key = (document.getElementById('key')||{}).value || '';
    body.expect_mode = (document.getElementById('expect')||{}).value || 'any';
    clearKey = true; }
  await fetch('/api/action', {method:'POST',
    body: JSON.stringify(body)}); load(); }
load(); setInterval(load, 4000);
"""


class ClientControl:
    def __init__(self, host: str, port: int,
                 license_key: str | None = None,
                 expected_mode: str | None = None):
        self.host, self.port = host, port
        self.client: LanternClient | None = None
        self.log: list[str] = []
        self.lock = threading.Lock()
        # A key supplied at startup is held only here, used as the
        # connect default, and never sent to the browser.
        self._startup_key = license_key
        self.expected_mode = expected_mode
        self.key_supplied = False
        self.key_masked: str | None = None
        self.mode_error: str | None = None

    # -- state ---------------------------------------------------------
    def _client_mode_error(self):
        c = self.client
        if c is not None:
            if c._fatal is not None:
                return str(c._fatal)
            if c._mode_error is not None:
                return str(c._mode_error)
        return self.mode_error

    def api(self, method, path, body):
        if method == "GET" and path == "/api/state":
            c = self.client
            mode_error = self._client_mode_error()
            connected = bool(c and c.session_id and c._fatal is None
                             and c._mode_error is None and not c._closed)
            return 200, {
                "connected": connected,
                "session": c.session_id if c else None,
                "node": c.node_id if c else None,
                "mode": c.mode if c else None,
                "mode_source": c.mode_source if c else None,
                "expected_mode": self.expected_mode or "any",
                "key_supplied": self.key_supplied,
                "key_masked": self.key_masked,
                "mode_error": mode_error,
                "integrity": ({"tags_applied": c._tags_applied,
                               "tags_verified": c._tags_verified,
                               "failures": c._integrity_failures,
                               "errors": list(c.integrity_errors)}
                              if c else {"tags_applied": 0,
                                         "tags_verified": 0,
                                         "failures": 0, "errors": []}),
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
                except (LanternModeError, LanternIntegrityError) as exc:
                    self.mode_error = str(exc)
                    self.log.append(f"{action} -> ERROR {exc}")
                    return 200, {"ok": False, "error": str(exc)}
                except (LanternError, OSError, RuntimeError) as exc:
                    self.log.append(f"{action} -> ERROR {exc}")
                    return 200, {"ok": False, "error": str(exc)}
        return 404, {"error": "not found"}

    # -- actions ---------------------------------------------------------
    def _connect(self, body, key):
        """Fresh client + HELLO with `key`. On a mode/integrity error
        the control is left disconnected — never a silent fallback to
        a previous key."""
        node = body.get("node") or "pump-7"
        expect = body.get("expect_mode")
        expect = None if expect in (None, "", "any") else expect
        client = LanternClient(self.host, self.port, expected_mode=expect)
        client.connect()
        try:
            w = client.hello(node, license_key=key or None)
        except Exception:
            self.client = None
            raise
        self.client = client
        self.expected_mode = expect
        self.key_supplied = bool(key)
        self.key_masked = mask_key(key)
        self.mode_error = None
        return w

    def _act(self, body):
        action = body.get("action")
        if action == "connect":
            key = body.get("license_key") or self._startup_key
            w = self._connect(body, key)
            self.log.append(
                f"HELLO/AUTH -> session {w['session']} "
                f"mode={self.client.mode} "
                f"key={'supplied' if key else 'none'}")
            return w
        if action == "switch":
            old = self.client
            old_mode = old.mode if old else None
            if old is not None:
                try:
                    old.bye()
                except Exception as exc:  # best-effort; logged, not fatal
                    self.log.append(f"switch: BYE of old session "
                                    f"failed ({exc})")
                self.client = None
            key = body.get("license_key") or None
            w = self._connect(body, key)
            self.log.append(
                f"mode changed: {self.client.mode} (was {old_mode}) "
                f"· key {self.key_masked} · session {w['session']}")
            return w
        c = self.client
        if c is None:
            raise RuntimeError("not connected")
        if self.mode_error is not None:
            raise RuntimeError(self.mode_error)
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
            self.key_supplied = False
            self.key_masked = None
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
    ap.add_argument("--license-key",
                    default=os.environ.get("LANTERN_LICENSE_KEY"))
    ap.add_argument("--expect-mode",
                    choices=["any", "secured", "unsecured"],
                    default=os.environ.get("LANTERN_EXPECT_MODE", "any"))
    args = ap.parse_args(argv)
    expect = None if args.expect_mode == "any" else args.expect_mode
    ctl = ClientControl(args.host, args.port, license_key=args.license_key,
                        expected_mode=expect)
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

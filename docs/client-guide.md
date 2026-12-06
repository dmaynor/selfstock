# Lantern Client Guide

## Library

```python
from lantern.client import LanternClient

c = LanternClient("127.0.0.1", 9773)      # secret via LANTERN_SECRET
c.connect()
welcome = c.hello("pump-7")               # HELLO -> CHALLENGE -> AUTH
print(welcome["mode"])                    # "secured" or "unsecured" — set by your license key
c.subscribe("relay/site-a/telemetry")
c.set("sample_interval_s", 5)
ack = c.publish("relay/site-a/telemetry",
                {"raw_value": 42.0, "ambient": 21.5})
print(ack["compensated"])                 # MCE-compensated value
c.retry_last()                            # idempotent retry (deduped)
tel = c.telemetry()                       # TELEMETRY -> trust band
rows = c.query("relay/site-a/telemetry")  # history
c.drop()                                  # simulate a network drop
c.reconnect_and_resume()                  # session state intact
c.bye()
```

The client also controls the kiln (see kiln-guide.md for the plant
itself and its site).

**Operating mode.** The client library does not choose the mode;
it reports the mode the server set in `WELCOME` and, in a secured
session, attaches and verifies the per-message integrity tags
automatically — there is nothing extra to call. There is no mode
flag that could override the key: a flag that could would defeat
the point of setting the mode by key. What you can set is an
**expected mode**: if you configure one and `WELCOME` reports a
different mode, the client refuses to proceed (it drops the
connection without signing the session off and does not retry) —
an operator seatbelt, never a way to obtain secured mode.
Switching mode means switching keys and starting a new session;
mode never changes mid-session.

Asynchronous `DELIVER` frames from other publishers are collected in
`c.deliveries` by the client's reader thread. Server errors raise
`LanternError` with the error body (`code`, `name`, details).

## CLI

```bash
PYTHONPATH=protocol python3 -m lantern.client session --node pump-7
PYTHONPATH=protocol python3 -m lantern.client probe-mce \
    --values 0,25,50,75,100,150 --ambient 20
```

`probe-mce` publishes readings at the given raw values and prints the
compensated outputs — the intended way to *characterise* the
proprietary compensation engine experimentally, since its mapping
is not documented anywhere.

## Client control site

A browser UI for operating the client by hand — connect, run
commands, watch responses, deliveries, and your telemetry counters:

```bash
PYTHONPATH=protocol python3 -m lantern.webclient   # http://localhost:9781/
```

(In Docker Compose it is the `webclient` service.) The page ships
with light and dark themes, a visible toggle, and your OS preference
as the default.

The site shows the current session's mode as a persistent banner —
**SECURED**, **UNSECURED**, or **DEMO MODE** — from the server's
`WELCOME`. It is a display of the server's decision, not a
control: there is no mode switch on the site. The site is also
where you enter a license key and set an expected mode before
connecting, and where you disconnect and switch keys (a new key
means a new session, in the new key's mode).

## Telemetry you send

The client tracks its own counters — frames sent, errors seen,
retries, last-request latency, actions taken — and `telemetry()`
sends them as a `TELEMETRY` report (spec §8), including the
session's `mode` in both modes. The server stores the
report in the system database and returns a `trust_band`. Send
telemetry regularly: the safety monitor flags authenticated sessions
that stay silent for too long (rule S4), and your reports are the
server's window into client-side performance (rule S6 watches the
latency you report).

# Lantern Client Guide

## Library

```python
from lantern.client import LanternClient

c = LanternClient("127.0.0.1", 9773)      # secret via LANTERN_SECRET
c.connect()
welcome = c.hello("pump-7")               # HELLO -> CHALLENGE -> AUTH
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

## Telemetry you send

The client tracks its own counters — frames sent, errors seen,
retries, last-request latency, actions taken — and `telemetry()`
sends them as a `TELEMETRY` report (spec §8). The server stores the
report in the system database and returns a `trust_band`. Send
telemetry regularly: the safety monitor flags authenticated sessions
that stay silent for too long (rule S4), and your reports are the
server's window into client-side performance (rule S6 watches the
latency you report).

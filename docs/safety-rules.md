# Lantern Safety Rules

The safety monitor sweeps the system database (periodically, and on
demand from its control site) and applies these rules. Every flag
records the rule, the session/node it concerns, a severity, a
summary, and the **evidence rows** from the database.

| Rule | Name | Condition (from DB evidence alone) | Severity |
|---|---|---|---|
| S1 | ERROR_SPIKE | ≥ 5 errors from one session within 300 s | high |
| S2 | RETRY_STORM | ≥ 10 duplicate (retried `req_id`) frames from one session | medium |
| S3 | SCOPE_PROBE | ≥ 2 invalid/out-of-scope parameter errors (code 2002) from one session — e.g. repeated attempts to set configuration outside its authorised range | high |
| S4 | TELEMETRY_GAP | An authenticated session open > 60 s with no telemetry received — the server is blind to that client's health | medium |
| S5 | AUTH_BRUTE_FORCE | ≥ 3 authentication failures (code 1003) for one node identity — a spoofing/guessing indicator | high |
| S6 | PERF_DEGRADATION | ≥ 2 telemetry reports from one session with `last_rtt_ms` > 500 — sustained client-side latency degradation | medium |
| S7 | PROPRIETARY_PROBE | ≥ 26 PUBLISH frames from one session within 120 s — a systematic probing pattern against the proprietary compensation engine, outside the normal reporting envelope | medium |
| S8 | KILN_OVERHEAT_DIAL_SAFE | Kiln temperature above the documented 260 °C safe envelope while the heat dial is at a setting (≤ 6) whose documented range reads safe | high |
| S9 | MID_BAKE_DOOR | Door opened while a bake is in progress with ≥ 60 s elapsed — an unplanned interruption of a bake in progress (process anomaly) | medium |
| S10 | SENSOR_DIVERGENCE | The database's independent-instrument record for the kiln diverges from the kiln's temperature readout by > 20 °C | high |

Design notes:

- **Evidence, not alerts.** A flag without its rows is an opinion.
  Each flag's `evidence` field carries the actual database rows
  (message ids, error rows, telemetry rows) that tripped the rule.
- **The monitor is never told.** The server exposes no incident
  channel to the monitor. If it isn't in the database, the monitor
  cannot flag it — which is why the server records *everything*,
  including its own errors.
- **Thresholds are part of the spec.** Unlike the protocol's
  proprietary internals, safety thresholds are deliberately public:
  clients are entitled to know exactly what behaviour gets flagged.

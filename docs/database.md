# Lantern System Database

One SQLite database is the shared evidence store for the whole
system (path from `LANTERN_DB` / `--db`). The **server writes** what
happens; the **monitor writes** what it concludes; humans write
acknowledgements through the monitor control site.

## Schema

| Table | Written by | Contents |
|---|---|---|
| `sessions` | server | One row per session: `session`, `node_id`, `state`, `opened_at`, `last_seen`, `detached`, plus the session's operating-mode record: `mode` (`secured` / `unsecured`), `mode_source`, `secured_capable` (1/0, or NULL when capability is honestly unknown, e.g. demo operation), `key_fp` (a short fingerprint of the key — the raw key is never stored), `features_snapshot` (JSON — the feature set validated when the session signed in), `mode_decided_at`, and `integrity_failures` (count of the session's rejected secured frames) |
| `messages` | server | Every frame received: `t`, `session`, `direction`, `type`, `req_id`, `duplicate` (1 when the frame was an idempotent retry of an earlier `req_id`), `mode` (the session's mode), `integrity_status` (`not_applicable`, `verified`, `missing`, `invalid`, `skipped_unsecured`, or `duplicate_cached`) |
| `mode_events` | server | Append-only mode history: `session_mode`, `mode_change`, `resume_mode`, and `key_change` events, each with its from/to values |
| `integrity_failures` | server | One row per rejected secured frame: session, node, frame type, `seq`, and reason. (The same failures also appear in `errors` with code 1007.) |
| `errors` | server | Every error returned: `t`, `session`, `node_id`, `code`, `name`, `detail` |
| `state_changes` | server | Lifecycle events: connect, hello, auth, subscribe, publish, throttle, detach, resume, bye, session_destroyed |
| `telemetry` | server | Every `TELEMETRY` report: `t`, `session`, `node_id`, `payload` (JSON), `trust_band` returned |
| `kiln_state` | server (kiln service) | Kiln samples and events: `t`, `temperature_c` (the kiln readout), `heat_dial`, `fuel_flow`, `door_open`, `bake_active`, `bake_elapsed_s`, `event`, `detail`, `actual_c` (an independent instrument's reading, recorded for the monitor's dual-sensor check) |
| `monitor_checks` | monitor | One row per safety sweep: `t`, `rules_run`, `flags_raised` |
| `flags` | monitor | Rule violations: `t`, `rule`, `session`, `node_id`, `severity`, `summary`, `evidence` (JSON — the DB rows behind the flag), `status` (`open`/`acknowledged`/`dismissed`) |
| `acknowledgements` | humans via monitor control site | `t`, `flag_id`, `actor`, `action`, `note` |

## Who writes what, and why it matters

The split is the safety design. The server is a *witness*, not a
judge: it records frames, errors, state changes, and telemetry
verbatim and draws no conclusions. The monitor is the *judge*: it
reads only these tables, applies the rules in safety-rules.md, and
records its flags — with the evidence rows copied into the flag
itself, so a flag can be audited without trusting the monitor's
summary. If the server and monitor disagree, the tables are the
ground truth both are accountable to.

The session's mode is recorded when it is decided (at sign-in) so
the monitor can judge mode and integrity evidence (rules S11–S13)
against the mode the session was actually in. Rows written before
operating modes existed keep a NULL mode and are never flagged by
the mode rules.

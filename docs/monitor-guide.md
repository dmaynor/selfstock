# Lantern Monitor Guide

The monitor is a **safety monitor**. It has two faces:

1. **Live observation** — the monitor listener on the server
   (read-only stats, sessions, event tail) and the monitor CLI.
2. **Safety oversight** — a rule engine that sweeps the *system
   database* on an interval and flags unsafe performance or actions,
   storing each flag with the database rows that evidence it. The
   server never notifies the monitor about incidents; conclusions
   come from DB evidence alone. Rules are specified in
   safety-rules.md.

## CLI

```bash
PYTHONPATH=protocol python3 -m lantern.monitor stats      # live counters
PYTHONPATH=protocol python3 -m lantern.monitor sessions   # session rows (with each session's mode)
PYTHONPATH=protocol python3 -m lantern.monitor tail --n 20
PYTHONPATH=protocol python3 -m lantern.monitor watch      # live dashboard
PYTHONPATH=protocol python3 -m lantern.monitor check --db lantern.db
#   ^ one safety sweep: prints newly raised flags + all open flags
```

## Monitor control site

The human face of the safety monitor — live stats, every flag with
its evidence, check history, a "run safety sweep now" button, and
acknowledge/dismiss actions (recorded in the database):

```bash
PYTHONPATH=protocol LANTERN_DB=lantern.db \
  python3 -m lantern.webmonitor        # http://localhost:9782/
```

Started this way, the control-site process also runs the periodic
safety sweep (default every 5 s, `--check-interval`). Light and dark
themes, visible toggle, OS preference by default.

The site has a **Sessions & modes** view: every session with its
mode badge (SECURED / UNSECURED / DEMO MODE), its mode source, and
the recorded mode events. Flags raised under rules S11–S13
(safety-rules.md) concern mode contradictions and integrity
failures; each flag records the session's mode at the time it was
raised, and its evidence rows are the recorded session, message,
and integrity-failure rows, as with every rule.

## Flag lifecycle

`open` → (human reviews the evidence on the control site) →
`acknowledged` or `dismissed`. Both actions are written to the
database's `acknowledgements` table with the actor and time, and the
flag's status is updated. Flags are never deleted: the audit trail
is the point.

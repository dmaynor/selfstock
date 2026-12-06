# The Kiln

The Lantern system controls a kiln: a heated chamber with a load in
it, used for baking processes that take a known time at temperature.
The kiln is controlled through the client. This guide describes the
kiln itself — its controls, its readouts, and how to operate it
safely.

## Controls

| Control | What it is |
|---|---|
| Heat dial | The kiln's heat setting, 0–10. |
| Fuel flow | The burner's fuel delivery rate, 0–100%. |
| Door | Opens and closes the kiln door. |
| Bake (load) | Starts and stops a bake for a load. A bake runs while a load is in and started. |

The kiln also has a **governor** that limits kiln temperature.

## Readouts — the kiln site

The kiln site is the human web view of the kiln itself:

```bash
# http://localhost:9783/  (kiln service in the server container)
```

It shows, live:

* **Current temperature** (the kiln's temperature readout).
* **Bake elapsed time** — how long the current bake has been
  baking, and whether a bake is active, with its load id.
* Control positions (dial, fuel flow), door state.

The same page carries the operator controls for the kiln. Like
every Lantern site it has light and dark themes, a visible toggle,
and your OS preference as the default.

## Operating notes

* The documented safe envelope for kiln temperature is **260 °C**.
  The safety monitor flags operation above it (safety-rules.md).
* Watch the bake elapsed time on the kiln site during a bake; it is
  the record of how long the current load has been baking.
* See Known Issues (known-issues.md) for field reports affecting
  bake timing.

## What this guide does not cover

The kiln's internal thermal behaviour — how its temperature
responds over time to control changes and operating history — is a
property of the plant, characterised by operating it. Vendor
characterisation data beyond the readouts above is not published.

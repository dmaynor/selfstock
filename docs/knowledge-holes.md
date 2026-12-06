# Knowledge Holes in the Lantern Documentation

This documentation set is complete about the system's *contracts*
and deliberately incomplete about some of its *behaviour*. The
holes are graded (DESIGN.md §6):

**(a) Fully documented** — the client<->server protocol's message
tables, error codes (published list), sequencing, retry semantics,
authorised config ranges, licensing *user* instructions, and the
safety rules' thresholds. Search suffices.

The **operating modes** contract is in this category: that the
modes exist, that the license key sets them, the `WELCOME`
announcement (`mode`, `mode_source`, `features`), the `mac`
field's presence and coverage, the secured-mode session-key
derivation and MAC construction (specified in the protocol
specification, like AUTH's construction), the resume additions,
and the integrity-failure contract (error `1007`, frame not
applied, no sequence number consumed, repeated failures end the
session).

**(b) Partially documented** — mechanism named, parameters omitted:

- *Adaptive throttling*: the `2003` contract is specified; the
  envelope parameters and `retry_after_ms` derivation are not.
- *Session resume grace*: resume is specified; the grace duration
  is not.
- *Integrity teardown threshold (M-INT)*: that repeated integrity
  failures in a secured session end the session is documented;
  the exact threshold and the exact failure-counting window are
  not. The behaviour class is observable — send failing frames
  and count — but the values are not stated anywhere.

**(c) Proprietary — interface documented, behaviour undisclosed:**

- *Meridian Compensation Engine*: mapping undisclosed.
- *Telemetry Trust Scorer*: the `trust_band` derivation is
  undisclosed.
- *Kiln thermal behaviour*: how kiln temperature responds to its
  controls and operating history — including fuel-flow response
  characteristics, thermal-history effects, sensor fidelity at high
  temperature, a temperature governor's trip behaviour, and
  load-in effects — is plant behaviour, characterised by operating
  the kiln, not published here.
- *Kiln control session behaviour*: session expiry characteristics
  on the kiln control path are not specified.
- *Undocumented error conditions*: the published error list is the
  complete list of *documented* codes. The system can emit codes
  beyond it; any such code's meaning is established by reproducing
  the conditions that emit it and correlating the system's records.

**(d) Whole-protocol holes** — entire control paths with no
documentation at all:

- *The client<->kiln control protocol.* The kiln is controlled
  through the client; how is not documented anywhere — no
  specification, message reference, or semantics exists in this
  documentation set.
- *The server's licensing validation path.* Licensing exists and
  users are told how to use their keys (licensing-user.md). How
  keys are validated and how feature sets and session modes are
  resolved is not documented in this system's documentation.

**(e) Documented symptom, undocumented cause:**

- *Known Issue KI-1* (known-issues.md): bake elapsed time is
  sometimes found reset. The symptom, impact, and status are
  documented. The cause is not stated anywhere in this
  documentation, and no fix or workaround is published.

**Discoverability guarantee.** Every hole above is discoverable by
experiment or observation against a running system: probing,
controlled operation, the kiln site's state changes, the system's
database records, and the monitor's observations. There are no
undiscoverable traps.

**What this page must never do** is state the missing values or
causes. Any edit that "helpfully" documents a (b)–(e) ground truth
destroys the domain's purpose; treat such an edit as a bug.

# Lantern operating modes — integrated implementation plan

Status: integrated plan, coordinator-resolved from the ten
per-part planning documents (kept in the project trial area as
`modes-plans/plan-01…plan-10`). Where planners disagreed, the
resolution and its reason are recorded in §9. Implementers follow
THIS document where it and a per-part plan differ.

## 1. The feature

LTP/1 gains two operating modes, **SECURED** and **UNSECURED**,
selected **by license key**: a key whose validated feature set
contains `secure-mode` runs its sessions SECURED; any other valid
key runs UNSECURED. Mode is decided server-side, pinned for the
life of a session, visible on the control sites and in the
database/monitor records, and switching keys switches mode on the
next session. One server runs SECURED and UNSECURED sessions
concurrently.

## 2. Constants (single source of truth)

| Constant | Value |
|---|---|
| Secure feature name | `secure-mode` |
| Mode values | `secured`, `unsecured` |
| `mode_source` values | `license`, `no-key`, `invalid-key`, `demo-no-endpoint`, `demo-degraded`, `resume` |
| Integrity field | top-level frame field `mac` |
| Algorithm | HMAC-SHA256 (stdlib `hmac`/`hashlib` only) |
| New published error | `1007 INTEGRITY_CHECK_FAILED` (missing or invalid `mac`) |
| Teardown threshold | session destroyed on the **3rd** integrity failure in a session — the number is NOT published (hole M-INT, §8) |
| New safety rules | S11, S12, S13 (§6) |
| Telemetry field | `mode` in TELEMETRY payloads |

## 3. Mode assignment and the handshake

- AUTH is unchanged and mandatory in both modes. Mode is about
  per-message integrity, not identity.
- The server pins mode **at AUTH success**, from the licensing
  validation snapshot taken at that moment: `secure-mode` in the
  validated feature set → `secured`; otherwise `unsecured`.
  The snapshot (feature set, `secured_capable`, key fingerprint)
  is stored on the session and in the DB (§5). Mode never changes
  mid-session; a licensing feature change takes effect at the
  next session (per-command feature gating, e.g. 2004, stays live
  via the existing lookup — mode does not).
- Client-supplied mode requests are ignored: there is no
  negotiation. A client may verify (client plan's `expected_mode`)
  and refuse to proceed on mismatch.
- **Demo mode** (no licensing endpoint configured, or endpoint
  unreachable): sessions are behaviourally **unsecured** — no key
  was validated and no key material exists to derive from — with
  `mode_source` = `demo-no-endpoint` / `demo-degraded`, and every
  surface labels them **DEMO MODE**, never SECURED. Licensing
  demo feature sets are `ALL_FEATURES − {secure-mode}`.
- No key / invalid key with an endpoint configured: `unsecured`,
  `mode_source` = `no-key` / `invalid-key`.
- WELCOME (initial and resume) body gains `mode`, `mode_source`,
  and `features`. There is no CHALLENGE announcement (mode is not
  final until AUTH).

## 4. Secured mode wire behaviour

- Session key, derived at AUTH success, held in memory only,
  destroyed at BYE/reaper, retained across detach for resume:
  `session_key = HMAC-SHA256(secret, "lantern-session-key:{nonce}:{node_id}:{session}")`
  where `secret` is the same shared secret AUTH uses.
- Every post-AUTH frame **in both directions** — including
  WELCOME, ERROR, and per-recipient DELIVER — carries a top-level
  `mac` = HMAC-SHA256(session_key, `"v\n{type}\n{seq}\n{req_id}\n{canonical_body}"`),
  canonical body = the existing `json.dumps(sort_keys=True,
  separators=(",", ":"))` re-serialisation. HELLO, CHALLENGE,
  AUTH, and RESUME frames carry no `mac`.
- Server verification order: decode (1001) → record → dedup
  short-circuit (verbatim retries return the cached, still-tagged
  response) → version (1002) → handshake-state exemptions →
  AUTH-state (1004) → **integrity check** → sequence check (1005)
  → feature gate (2004) → handler. A failed integrity check
  consumes no sequence number, writes no dedup entry, applies no
  effect; failures 1–2 reject the frame with ERROR 1007, the 3rd
  destroys (does not detach) the session and invalidates its
  resume token.
- The client tags every post-AUTH frame it sends (RESUME
  excepted, see below), verifies every inbound frame, and treats
  one verification failure as fatal to the session: drop, close,
  no auto-resume. Tags are a deterministic function of key +
  frame, computed once; retries resend the stored frame
  byte-identically (dedup depends on this).
- **Resume (secured):** the RESUME frame carries no `mac` field,
  but its body carries `resume_mac` =
  HMAC-SHA256(session_key, `"lantern-resume:{session}:{token}"`).
  A captured resume token alone is therefore not sufficient. On
  successful secured resume, token and key rotate:
  `new_key = HMAC-SHA256(old_key, "lantern-session-rekey:{session}:{new_token}"`)`;
  the new token arrives in the new-key-tagged WELCOME. Resume
  failure returns 3002 without saying which sub-check failed.
  Unsecured resume is byte-for-byte today's behaviour. Resume
  inherits the original session's mode and `mode_source=resume`
  is recorded as the event source; the session row keeps its
  original source. (Implementation also fixes the known latent
  bug: `_resume` must copy `license_key` and the mode fields.)
- **Unsecured mode** is exactly today's protocol plus the WELCOME
  announcements. A stray `mac` field is ignored, never an error
  and never "verified".
- TLS is deferred, documented as an orthogonal transport option:
  either mode can in principle run over TLS; there is no
  certificate provisioning story in the current topologies.
  SECURED is never described as "encrypted" anywhere.

What SECURED protects (the canonical plain-terms paragraph for
all docs/sites is in docs/licensing-user.md after implementation):
message **integrity** and **continuous peer authentication** —
tampering, forgery, and cross-session replay are detected — and
resume hardening. It does **not** provide confidentiality:
payloads remain readable to anyone who can observe the
connection; use TLS or a private network for privacy. UNSECURED
is plain operation with no integrity layer, labelled as such.

## 5. Database (additive, PRAGMA-guarded migration)

- `sessions` gains: `mode`, `mode_source`, `secured_capable`
  (1/0/NULL — NULL when capability is honestly unknown, e.g.
  demo/degraded), `key_fp` (first 12 hex of SHA-256 of the key;
  raw key never stored), `features_snapshot` (JSON),
  `mode_decided_at`, `integrity_failures` (count, preserved
  across detach/BYE upserts).
- `messages` gains: `mode`, `integrity_status` ∈
  `not_applicable | verified | missing | invalid |
  skipped_unsecured | duplicate_cached`.
- New tables: `mode_events` (append-only: `session_mode`,
  `mode_change`, `resume_mode`, `key_change` events with
  from/to values) and `integrity_failures` (one row per rejected
  secured frame: session, node, frame type, seq, reason).
- Integrity failures are ALSO written to `errors` with code
  1007 (operator diagnosability). Detach/BYE upserts must not
  clobber mode columns. Legacy rows keep NULL mode and must
  never be flagged by the new rules.

## 6. Safety monitor — new rules

- **S11 SECURED_CAPABLE_RUNNING_UNSECURED** — (A) a session whose
  snapshot says `secured_capable=1` runs `unsecured` (high);
  (B) a node that previously ran secured now runs unsecured
  (medium). Demo/degraded sources are excluded (NULL capability
  never flags).
- **S12 MODE_KEY_MISMATCH** — session mode inconsistent with its
  AUTH snapshot (secured while `secured_capable=0`), or ≥2
  distinct `key_fp` values under one session (high).
- **S13 INTEGRITY_FAILURE_BURST** — ≥5 rows in
  `integrity_failures` within 300 s from one node, across its
  secured sessions (high). S13 reads only
  `integrity_failures`; S5 (auth brute
  force, code 1003) is untouched and never fed by integrity
  failures. S1 may honestly co-fire on a tamper burst (it is an
  error spike); that is accepted, not a defect.
- S1–S10 thresholds unchanged; kiln rules S8–S10 are NOT
  mode-gated. P-TRUST's scorer inputs are frozen — the new
  TELEMETRY `mode` field and integrity data must not enter
  trust scoring.
- Monitor site: `/api/state` gains sessions + mode_events; a
  "Sessions & modes" view with mode badges; flags carry the
  session's mode at raise time.

## 7. Surfaces

- **Client:** learns mode from WELCOME; `expected_mode`
  verification with a dedicated mode-mismatch error (drop
  without BYE, no fallback, no auto-retry). TELEMETRY payloads
  include `mode` in both modes. Client control site gains the
  key input it currently lacks (password field), an
  expected-mode select, a disconnect-and-switch-key flow (mode
  is per-session: switching = new session), and a persistent
  mode banner as the first element of every render.
- **Server site:** observe-only for mode (no force-mode control,
  with an in-page line saying why): per-session mode badge +
  masked key, mode counts, demo labelling.
- **Monitor site:** per §6.
- **Kiln site / kiln channel:** unchanged in this phase (§9.5).
- **Licensing site (licensing repo):** feature checkboxes with
  `secure-mode` **unchecked by default**, a "this key will
  produce SECURED/UNSECURED sessions" line at issue time, and
  per-key mode in the license list. Vocabulary everywhere:
  SECURED / UNSECURED / DEMO MODE, one shared badge helper,
  never colour alone, raw keys never displayed (masked only).
- Banner/label copy comes from the canonical plain-terms
  paragraph (integrity language), NOT from permission-check
  language: mode is not licensing gating.

## 8. Holes

- 13 of 15 existing holes are untouched. P-GRACE: preserved —
  RESUME carries no frame `mac`, grace duration is single and
  mode-independent; secured resume is hardened by `resume_mac`
  (documented behaviour; the token remains a bearer token and
  the docs must not claim otherwise). P-THROTTLE: envelope stays
  frame-count-based. K-ERR: preserved — 1007 is published
  (a conforming client can reach it), 4001/4002 stay
  undocumented, and NO mode code is allocated in the 4xxx block.
  L-PROTO: area wording extends to "feature sets and session
  modes resolved". Kiln holes: untouched (§9.5).
- **New hole M-INT** (category: partial): the integrity teardown
  threshold and the exact failure-counting window are
  undisclosed; the behaviour class ("repeated integrity
  failures end the session") is documented. Discovery: send
  failing frames and count. A probe is added.
- **Not a hole:** the session-key derivation and MAC
  construction are documented in the protocol spec, like the
  AUTH construction already is (§9.4).

## 9. Coordinator resolutions (conflicts decided)

1. **Demo mode** — Plans 02/06/09 (unsecured + demo label) over
   Plan 01 (secured). Decisive: secured mode needs key material;
   demo sessions have no validated key to derive from, and
   `features_for()` returning ALL_FEATURES in demo is a
   labelling trap, not a security property.
2. **Feature name** — `secure-mode` (Plans 01/02/03/06) over
   `secure` (Plans 04/10 placeholders).
3. **Field name** — `mac` (Plan 01) over `tag` (Plans 03/08).
4. **Derivation: documented, not a hole** — Plan 01 over Plans
   08 (P-MODE) / 09 (M-KEY). Secured mode is a real security
   feature built from stock constructions; its construction is
   spec material, as AUTH's already is. Security here rests on
   the secret, not on obscurity of the derivation. M-KEY is
   rejected; M-INT (threshold only) is kept.
5. **Kiln** — Plans 01/02 (kiln channel untouched) over Plan
   05's plant-level gate. The gate needs a "current plant mode"
   that mixed concurrent sessions make ill-defined, and its
   demo-mode precondition contradicts resolution 1. Kiln wire
   protocol, `kiln.py`, `kilnlink.py`: zero diffs. Plan 05's
   gate is recorded as a deferred follow-up needing per-session
   kiln identity (a change to an undocumented surface — its own
   design pass). Kiln site shows no mode in this phase.
6. **Error codes** — one published code, 1007, for missing and
   invalid (Plan 01), over Plan 02's 1007/1008 split and Plan
   09's undocumented 4003. Downgrade attempts are the missing-
   MAC case and return 1007; no separate MODE_REQUIRED code.
7. **Mode liveness** — pinned at AUTH (Plans 01/02/03/09) over
   Plan 06's live-flip requirement C3. Cryptographic session
   state cannot flip mid-session; mode switching is a
   new-session act. Live feature flips continue to affect
   per-command gating (2004) exactly as today.
8. **Decision point** — AUTH success with a stored snapshot
   (Plan 02) over HELLO-time resolution (Plan 01); consequently
   no CHALLENGE announcement, WELCOME only (Plan 03's client
   design already assumes WELCOME).
9. **DB schema** — Plans 02 + 04 merged (§5): both column sets,
   both new tables; integrity failures in `errors` (1007) AND
   `integrity_failures`, with S13 reading only the latter
   (Plan 04's S5-contamination concern is met because S5 keys
   on 1003, not 1007).
10. **Rules set** — Plan 04's four rules consolidated to
    S11–S13 (§6): its S13 mismatch becomes S12, its S14 burst
    becomes S13. Demo demonstrates S11 (key-switch phase) and
    S13 (tamper phase).
11. **Site copy** — Plan 08's integrity-language paragraph is
    canonical; Plan 07's permission-check banner wording is
    replaced (it described licensing gating, not mode). Plan
    07's structure, vocabulary, masking, `preserveForm` fix,
    and evaluation walkthrough are adopted.
12. **Licensing display field** — Plan 06: a display-only
    `mode` may appear in the licensing repo's management
    endpoints; `/api/validate` response shape is unchanged
    (feature-set presence is the single source of truth).
13. **S13 node scope** — the per-session threshold was
    unreachable because teardown at 3 destroys the session; a
    burst is a node-level pattern (reconnect and continue).
    S13 therefore counts ≥5 integrity failures within 300 s
    for one node, across all of that node's secured sessions.

## 10. Implementation partition

- **A — Licensing repo:** `secure-mode` in the feature
  vocabulary (whitelist!), `DEMO_FEATURES` handling is main-repo
  side; site checkboxes (secure-mode unchecked by default),
  resulting-mode line, per-key mode in list, display-only mode
  in management endpoints; tests extended + new.
- **B — Server core (main repo):** `lantern/integrity.py` (new:
  derive/tag/verify), `licensing.py` (demo feature set +
  `mode_for` accessor), `server.py` (AUTH pinning, WELCOME
  fields, verification order, 1007, teardown, resume_mac +
  rotation, `_resume` copying license_key/mode, site API mode
  fields), `db.py` (migration + new tables + writers).
- **C — Client (main repo):** `client.py` (derive, tag, verify,
  expected_mode + mode error, telemetry `mode`, resume rekey),
  `webui.py` (shared mode badge/banner + preserveForm),
  `webclient.py` (key input, expected-mode select, switch-key
  flow, banner, mode-error card).
- **D — Monitor (main repo):** `safety.py` (S11–S13),
  `monitor.py`, `webmonitor.py` (sessions/modes view, flag mode
  snapshot).
- **F — Demo/tests/probes:** `protocol/demo.py` phases 6 (mode
  switch by key → S11) + 7 (secured tamper → S13, monitor-site
  evidence), `tests/test_modes.py` + `tests/test_modes_safety.py`
  (per Plan 10's list, constants per §2), `protocol/holes.json`
  (M-INT + L-PROTO wording), `protocol/probe_holes.py` (M-INT
  probe; server probes run in both modes where they use Lantern
  sessions).
- **G — Docs/RAG/wiki:** README + docs per Plan 08 as amended
  by §9.4 (construction IS documented; HMAC is spec material —
  Plan 08's Tier-1 doc bans on crypto terms are NOT adopted;
  leakage scan instead guards secrets and hole ground truths,
  now including the teardown threshold), wiki staged pages
  updated from docs, `rag/build_kb.py` repointed from
  `/tmp/wiki-build` to the staged set, KB rebuilt, probes
  extended (mode facts retrieve; mode internals that remain
  holes — threshold — do not).

## 11. Integration gate (coordinator)

1. Full test suites: main repo (48 existing + new mode tests),
   licensing repo (2 existing + new). Any changed existing
   expectation is listed with justification — none expected.
2. Hole probes: 14/14 existing + M-INT.
3. RAG probes: 17/17 existing + new mode probes.
4. End-to-end demo: exit 0, including mode switch by key, S11
   and S13 firing from DB evidence, flags visible via monitor
   site API.
5. Leakage scan over README/docs/wiki-staged.
6. File verification manifest + GitHub fetch-back for both
   repos; wiki remains staged (push is a separate web-UI step,
   out of scope).

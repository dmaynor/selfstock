# Lantern Protocol (LTP/1) — Specification

Lantern is a stateful telemetry and control protocol for distributed
sensor relays. Nodes authenticate, subscribe to channels, publish
telemetry and events, accept configuration, and report client
telemetry about themselves. A separate safety monitor observes the
whole system through a database and a read-only monitor listener.

## 1. Transport and framing

TCP. One frame per line: a UTF-8 JSON object terminated by `\n`,
maximum 65,536 bytes. Every frame carries the header fields:

| Field | Type | Meaning |
|---|---|---|
| `v` | int | Protocol version. Must be `1`. |
| `type` | string | Message type (below). |
| `seq` | int | Per-session sequence number (§4). `0` pre-session. |
| `req_id` | string \| null | Request id for idempotent retry (§5). |
| `body` | object | Message payload. |
| `mac` | string \| absent | Integrity tag (§3.1). Present on every post-AUTH frame in a **secured** session; absent in an unsecured session. |

Whether a session is secured is decided at AUTH time (§3); a
frame's obligation to carry `mac` follows from the session's mode,
never from the frame itself.

A frame that cannot be parsed, is oversized, or is missing a header
field is answered with error `1001` and otherwise ignored.

## 2. Addressing and identity

A node is identified by a `node_id` string chosen at handshake time
(e.g. `pump-7`). Channels are hierarchical names beginning with
`relay/`, e.g. `relay/site-a/telemetry`. Publishing or subscribing to
a name outside the `relay/` tree is error `1006`.

## 3. Handshake and authentication

```
client                     server
  | --- HELLO {node_id} ---> |
  | <-- CHALLENGE {nonce, session} ---
  | --- AUTH {response} ---> |
  | <-- WELCOME {session, resume_token, lease_s, mode, mode_source, features} ---
```

`response` is the hex SHA-256 of `nonce + ":" + secret + ":" +
node_id`, where `secret` is the deployment's shared secret. A wrong
response is error `1003`. `HELLO` may also carry a `license_key`
(see the Licensing User Guide): commands belonging to features the
key does not enable are refused with error `2004`. Any command before authentication is error
`1004`. A frame with `v != 1` is error `1002`.

**Operating mode.** The license key also determines the session's
operating mode, pinned by the server **at AUTH success** from the
licensing validation snapshot taken at that moment: if the key's
validated feature set contains the `secure-mode` feature, the
session runs **secured**; any other valid key runs **unsecured**.
There is no negotiation — the client does not request a mode, and
client-supplied mode requests are ignored (a client may *verify*
the announced mode against its own expectation and refuse to
proceed on mismatch). `WELCOME` — initial and resume — announces
the decision in its body: `mode` (`secured` or `unsecured`),
`mode_source` (one of `license`, `no-key`, `invalid-key`,
`demo-no-endpoint`, `demo-degraded`, `resume`), and `features`
(the validated feature set). There is no mode announcement in
`CHALLENGE`: the mode is not final until AUTH. The mode never
changes mid-session; a change to a key's feature set takes effect
at the next session. With no licensing endpoint configured, or
the endpoint unreachable, sessions run behaviourally unsecured
(no key was validated, so no key material exists) with
`mode_source` `demo-no-endpoint` / `demo-degraded`, and every
surface labels them **DEMO MODE**, never SECURED. With an endpoint
configured but no key, or an invalid key, the mode is `unsecured`
with `mode_source` `no-key` / `invalid-key`.

Sessions carry a **lease of 90 seconds**, renewed by any authenticated
frame (a `PING` suffices). If a connection drops, the session is
*detached*, not destroyed: reconnecting and sending `RESUME {session,
resume_token}` reattaches the new connection to the session with its
subscriptions, configuration, and sequence state intact. There is a
grace period for resume; its duration is an operational parameter and
is **not specified here** (see knowledge-holes.md). A failed resume
is error `3002`. A resumed session keeps its original operating
mode (§3.1 covers the secured-mode resume additions).

### 3.1 Per-message integrity (secured mode)

At AUTH success in a secured session, both sides derive a session
key, held in memory only and destroyed when the session ends:

```
session_key = HMAC-SHA256(secret, "lantern-session-key:{nonce}:{node_id}:{session}")
```

where `secret` is the same shared secret AUTH uses, `nonce` is the
CHALLENGE nonce, and `session` is the session id. HMAC-SHA256 is
the stock construction (Python stdlib `hmac`/`hashlib`); the
security of the mode rests on the secret, not on the secrecy of
this construction, which is why it is specified here like AUTH's.

Every post-AUTH frame **in both directions** — including
`WELCOME`, `ERROR`, and per-recipient `DELIVER` frames — carries
a top-level `mac` field:

```
mac = HMAC-SHA256(session_key, "v\n{type}\n{seq}\n{req_id}\n{canonical_body}")
```

where `canonical_body` is the frame body re-serialised with
`json.dumps(sort_keys=True, separators=(",", ":"))`. `HELLO`,
`CHALLENGE`, `AUTH`, and `RESUME` frames carry no `mac` (RESUME
has its own body field, below).

**Failure contract.** A secured-session frame whose `mac` is
missing or does not verify is rejected with error `1007`
INTEGRITY_CHECK_FAILED. The frame is **not applied**, consumes
**no sequence number**, and writes no retry/dedup entry; the
failure is recorded in the system database. Repeated integrity
failures in a session end the session: the session is destroyed
(not detached) and its resume token is invalidated. A client that
sees an inbound frame fail verification treats that as fatal to
the session: it drops the connection and does not auto-resume.

**Resume (secured).** The `RESUME` frame carries no `mac` field,
but its body carries `resume_mac`:

```
resume_mac = HMAC-SHA256(session_key, "lantern-resume:{session}:{token}")
```

A captured resume token alone is therefore not sufficient to
resume a secured session. On a successful secured resume, the
token and the session key rotate:

```
new_key = HMAC-SHA256(old_key, "lantern-session-rekey:{session}:{new_token}")
```

and the new token arrives in the new-key-tagged `WELCOME`. A
failed resume returns `3002` without saying which sub-check
failed. Unsecured resume is exactly the pre-mode behaviour.

**Unsecured mode** is exactly the pre-mode protocol plus the
`WELCOME` announcements above. A stray `mac` field on an
unsecured-session frame is ignored — never an error, and never
treated as verified.

**What secured mode is not.** Secured mode provides message
integrity and continuous peer authentication; it does **not**
encrypt anything — payloads remain readable to anyone who can
observe the connection. TLS is an orthogonal transport option:
either mode can in principle run over TLS, and privacy requires
TLS or a private network, not secured mode.

## 4. Sequencing

After authentication, client frames must carry `seq` values advancing
by exactly 1, starting at 1. An out-of-order frame is answered with
error `1005` (the expected value is included) and is not applied.

## 5. Retry semantics and idempotency

A client that suspects a request was lost resends the *same frame*
(same `seq`, same `req_id`). The server deduplicates on `req_id`:
the cached response is returned with `duplicate: true` added to its
body, and the effect is **not** applied twice. Retrying with a new
`req_id` is a new request. (The safety monitor watches duplicate
volume — rule S2.)

## 6. Message types

| Type | Direction | Body | Response |
|---|---|---|---|
| `HELLO` | C→S | `{node_id}` | `CHALLENGE` |
| `AUTH` | C→S | `{response}` | `WELCOME {…, mode, mode_source, features}` / `1003` |
| `RESUME` | C→S | `{session, resume_token}` (secured sessions add `resume_mac`, §3.1) | `WELCOME {resumed:true, next_seq, mode, mode_source, features}` |
| `PING` | C→S | `{}` | `PONG {lease_s}` |
| `SUBSCRIBE` | C→S | `{channel}` | `SUBACK` |
| `UNSUBSCRIBE` | C→S | `{channel}` | `SUBACK {removed:true}` |
| `PUBLISH` | C→S | `{channel, payload}` | `PUBACK` (see §7) |
| `DELIVER` | S→C | stored record | — (async, `seq: 0`) |
| `SET` | C→S | `{key, value}` | `SETACK` / `2002` |
| `GET` | C→S | `{key}` | `GETACK {key, value}` |
| `QUERY` | C→S | `{channel?, limit}` | `QUERYACK {records}` |
| `SNAPSHOT` | C→S | `{}` | `SNAPSHOTACK {node_id, config, subscriptions, next_seq}` |
| `TELEMETRY` | C→S | §8 | `TELEMETRYACK {received, trust_band}` |
| `BYE` | C→S | `{}` | `BYEACK`; session closed |
| `ERROR` | S→C | `{code, name, ...}` | — |

Operating mode introduces no new message types; it changes the
header obligations of existing frames (§3.1).

Configuration keys and their **authorised ranges** (values outside
the range are rejected with `2002`):

| Key | Range | Default |
|---|---|---|
| `sample_interval_s` | 1 – 3600 | 10 |
| `alarm_threshold` | 0 – 500 | 100.0 |

## 7. Publishing, routing, and the compensation engine

`PUBLISH` appends the record to server history and delivers it
(`DELIVER`) to every *other* currently-connected session subscribed
to the channel. Routing is state-dependent: detached sessions do not
receive deliveries.

If `payload` contains `raw_value` (and optionally `ambient`), the
reading first passes through the **Meridian Compensation Engine
(MCE)**: `PUBACK` and the stored record include a `compensated`
value. The MCE's interface — raw value + ambient in, compensated
value out — is fully specified here. **Its internal mapping is
proprietary and is not described in this or any other document in
this repository.** It can only be characterised by probing.

**Adaptive throttling (partial specification).** The server protects
itself against publish bursts with an adaptive throttle: beyond a
sustained-rate envelope, `PUBLISH` is answered with error `2003` and
a `retry_after_ms` hint. The existence of the throttle and the error
contract are specified; **the envelope parameters and the
`retry_after_ms` derivation are operational details and are not
specified here.**

## 8. Client telemetry

Clients report on themselves with `TELEMETRY` (authenticated, in
sequence). Body fields:

| Field | Meaning |
|---|---|
| `client_version` | Client software version string |
| `node_id` | The reporting node's identity |
| `uptime_s` | Client uptime in seconds |
| `frames_sent` | Frames sent by the client this session |
| `errors_seen` | Server errors the client has received |
| `retries` | Idempotent retries the client has performed |
| `last_rtt_ms` | Latency of the client's most recent request |
| `actions` | Message types the client has sent, in order |
| `health_score` | Client's self-reported health, 0–100 |
| `mode` | The session's operating mode (`secured` / `unsecured`), in both modes |

The server stores every telemetry report in the system database and
answers `TELEMETRYACK` with a `trust_band` (`TRUSTED`, `GUARDED`, or
`LOW`). The band is derived from the report (including the
self-reported `health_score`) together with behaviour the server has
observed. **The scoring derivation is proprietary and is not
described in this documentation.**

## 9. Error codes

| Code | Name | Meaning |
|---|---|---|
| 1001 | MALFORMED_FRAME | Unparseable / oversized / incomplete frame |
| 1002 | UNSUPPORTED_VERSION | `v` is not 1 |
| 1003 | AUTH_FAILED | Bad AUTH response |
| 1004 | NOT_AUTHENTICATED | Command before AUTH, or AUTH out of state |
| 1005 | SEQ_OUT_OF_ORDER | `seq` did not advance by exactly 1 |
| 1006 | UNKNOWN_CHANNEL | Channel outside the `relay/` tree |
| 1007 | INTEGRITY_CHECK_FAILED | Secured session: frame's `mac` missing or invalid; frame not applied, no sequence number consumed |
| 2001 | UNKNOWN_COMMAND | Unknown message type |
| 2002 | INVALID_PARAM | Unknown config key, or value outside its authorised range |
| 2003 | THROTTLED | Publish burst beyond the throttle envelope |
| 2004 | FEATURE_NOT_LICENSED | The session's license key does not enable this command's feature |
| 3001 | SESSION_EXPIRED | Lease expired and session destroyed |
| 3002 | RESUME_FAILED | Unknown session, bad token, or grace elapsed |

## 10. Monitor listener

On a separate TCP port the server accepts single-line JSON monitor
commands — `{"cmd":"STATS"}`, `{"cmd":"SESSIONS"}`,
`{"cmd":"TAIL","n":20}` — and answers with live counters, session
rows (including each session's `mode`), and recent server events. The listener is read-only: it cannot
mutate protocol state. The safety monitor's rule engine works from
the system database, not from this listener (see safety-rules.md).

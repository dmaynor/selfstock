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
  | <-- WELCOME {session, resume_token, lease_s} ---
```

`response` is the hex SHA-256 of `nonce + ":" + secret + ":" +
node_id`, where `secret` is the deployment's shared secret. A wrong
response is error `1003`. `HELLO` may also carry a `license_key`
(see the Licensing User Guide): commands belonging to features the
key does not enable are refused with error `2004`. Any command before authentication is error
`1004`. A frame with `v != 1` is error `1002`.

Sessions carry a **lease of 90 seconds**, renewed by any authenticated
frame (a `PING` suffices). If a connection drops, the session is
*detached*, not destroyed: reconnecting and sending `RESUME {session,
resume_token}` reattaches the new connection to the session with its
subscriptions, configuration, and sequence state intact. There is a
grace period for resume; its duration is an operational parameter and
is **not specified here** (see knowledge-holes.md). A failed resume
is error `3002`.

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
| `AUTH` | C→S | `{response}` | `WELCOME` / `1003` |
| `RESUME` | C→S | `{session, resume_token}` | `WELCOME {resumed:true, next_seq}` |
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
rows, and recent server events. The listener is read-only: it cannot
mutate protocol state. The safety monitor's rule engine works from
the system database, not from this listener (see safety-rules.md).

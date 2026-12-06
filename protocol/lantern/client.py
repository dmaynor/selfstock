"""Lantern client library + CLI.

Library: LanternClient handles the handshake (HELLO -> CHALLENGE ->
AUTH -> WELCOME), sequence numbers, request ids, idempotent retry
(retry() resends the SAME req_id; the server deduplicates), session
resume after a dropped connection, and asynchronous DELIVER frames
(collected in .deliveries by a reader thread).

CLI:
  python3 -m lantern.client session   --node pump-7   # full demo session
  python3 -m lantern.client probe-mce --values 0,25,50,75,100,150
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import socket
import threading
import time
import uuid

from . import DEFAULT_PORT
from .frames import decode, encode, make

MODE_SECURED = "secured"
MODE_UNSECURED = "unsecured"
SECURE_FEATURE = "secure-mode"


# -- secured-mode integrity (modes-plan section 4) ----------------------
# The construction is fixed by the integrated modes plan: the session
# key is derived from the shared secret AUTH already uses, and every
# post-AUTH frame carries a top-level `mac`. These helpers live here
# (the client worktree has no lantern/integrity.py yet); the
# construction must match the server's byte for byte.

def derive_session_key(secret: str, nonce: str, node_id: str,
                       session: str) -> bytes:
    return hmac.new(
        secret.encode("utf-8"),
        f"lantern-session-key:{nonce}:{node_id}:{session}".encode("utf-8"),
        hashlib.sha256).digest()


def _canonical_body(body: dict) -> str:
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def compute_mac(key: bytes, frame: dict) -> str:
    """Tag for a frame dict without a `mac` field (deterministic:
    a pure function of key + frame, so retries resend it unchanged)."""
    canonical = (f"{frame['v']}\n{frame['type']}\n{frame['seq']}\n"
                 f"{frame.get('req_id') or ''}\n"
                 f"{_canonical_body(frame['body'])}")
    return hmac.new(key, canonical.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def verify_mac(key: bytes, frame: dict) -> bool:
    mac = frame.get("mac")
    if not isinstance(mac, str):
        return False
    return hmac.compare_digest(mac, compute_mac(key, frame))


def compute_resume_mac(key: bytes, session: str, token: str) -> str:
    return hmac.new(key, f"lantern-resume:{session}:{token}".encode("utf-8"),
                    hashlib.sha256).hexdigest()


def derive_rekey(old_key: bytes, session: str, new_token: str) -> bytes:
    return hmac.new(
        old_key,
        f"lantern-session-rekey:{session}:{new_token}".encode("utf-8"),
        hashlib.sha256).digest()


class LanternError(RuntimeError):
    def __init__(self, body: dict):
        self.body = body
        super().__init__(f"server error {body.get('code')} {body.get('name')}")


class LanternModeError(RuntimeError):
    """The server's declared session mode is missing, inconsistent,
    or not the mode the caller required. Raised after dropping the
    connection without BYE; there is no fallback to the other mode."""

    def __init__(self, expected, declared, detail: str = ""):
        self.expected = expected
        self.declared = declared
        self.detail = detail
        msg = (f"mode error: expected {expected or 'any'}, "
               f"server declared {declared!r}")
        if detail:
            msg += f" — {detail}"
        super().__init__(msg)


class LanternIntegrityError(RuntimeError):
    """A secured-mode frame failed integrity verification. Fatal to
    the session: the connection is dropped and never auto-resumed."""


def _normalize_expected_mode(value):
    if value is None:
        return None
    v = str(value).strip().lower()
    if v in ("", "any"):
        return None
    if v in (MODE_SECURED, MODE_UNSECURED):
        return v
    raise ValueError(f"unknown expected mode: {value!r}")


class LanternClient:
    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                 secret: str | None = None,
                 expected_mode: str | None = None):
        self.host, self.port = host, port
        self.secret = secret if secret is not None else os.environ.get(
            "LANTERN_SECRET", "lantern-dev-secret")
        if expected_mode is None:
            expected_mode = os.environ.get("LANTERN_EXPECT_MODE")
        self.expected_mode = _normalize_expected_mode(expected_mode)
        # Session mode, learned from WELCOME (None before handshake).
        self.mode: str | None = None
        self.mode_source: str | None = None
        self.session_features: frozenset = frozenset()
        # Secured-mode state. The session key is held in memory only:
        # never logged, never sent, never persisted. It is retained
        # across drop() so a secured RESUME can prove possession, and
        # cleared on BYE, on a mode error, and on any integrity failure.
        self._session_key: bytes | None = None
        self._integrity_active = False
        self._fatal: LanternIntegrityError | None = None
        self._mode_error: LanternModeError | None = None
        self._tags_applied = 0
        self._tags_verified = 0
        self._integrity_failures = 0
        self.integrity_errors: list[str] = []
        self.sock: socket.socket | None = None
        self.node_id: str | None = None
        self.session_id: str | None = None
        self.resume_token: str | None = None
        self.seq = 0
        self._pending: dict[str, dict] = {}
        self._cond = threading.Condition()
        self.deliveries: list[dict] = []
        self._reader: threading.Thread | None = None
        self._closed = False
        self._last_request: dict | None = None
        self._started = time.time()
        self._frames_sent = 0
        self._errors_seen = 0
        self._retries = 0
        self._last_rtt_ms = 0.0
        self._actions: list[str] = []

    # -- transport -----------------------------------------------------
    def connect(self) -> None:
        self.sock = socket.create_connection((self.host, self.port),
                                             timeout=10)
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        buf = b""
        try:
            while not self._closed:
                data = self.sock.recv(65536)
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    frame = decode(line)
                    if self._integrity_active and self._session_key is not None:
                        if verify_mac(self._session_key, frame):
                            self._tags_verified += 1
                        else:
                            self._poison(frame)
                            return
                    if frame["type"] == "DELIVER":
                        self.deliveries.append(frame["body"])
                    else:
                        with self._cond:
                            self._pending[frame.get("req_id") or ""] = frame
                            self._cond.notify_all()
        except (OSError, ValueError):
            pass

    def _poison(self, frame: dict) -> None:
        """One failed verification is fatal: the frame is not
        dispatched, key material is cleared, waiters are woken with
        the integrity error, and the socket is dropped. No retry and
        no auto-resume — the caller decides whether to start over."""
        self._integrity_failures += 1
        self.integrity_errors.append(
            f"integrity failure on {frame.get('type')} frame "
            f"seq={frame.get('seq')} req_id={frame.get('req_id')}")
        self._fatal = LanternIntegrityError(
            f"integrity check failed on {frame.get('type')} frame — "
            "session closed")
        self._session_key = None
        self._integrity_active = False
        with self._cond:
            self._cond.notify_all()
        self.drop()

    def _request_frame(self, msg_type: str, body: dict, *,
                       authenticated: bool = True,
                       timeout: float = 10) -> dict:
        if authenticated:
            if self._fatal is not None:
                raise self._fatal
            if self._mode_error is not None:
                raise self._mode_error
            self.seq += 1
            seq = self.seq
        else:
            seq = 0
        req_id = uuid.uuid4().hex[:12]
        frame = make(msg_type, body, seq=seq, req_id=req_id)
        if (authenticated and self.mode == MODE_SECURED
                and self._session_key is not None):
            # The tag is computed exactly once, here; the stored frame
            # (tag included) is what retry_last() resends verbatim.
            frame["mac"] = compute_mac(self._session_key, frame)
            self._tags_applied += 1
        self._last_request = frame
        self._frames_sent += 1
        self._actions.append(msg_type)
        t0 = time.time()
        self.sock.sendall(encode(frame))
        deadline = time.time() + timeout
        with self._cond:
            while req_id not in self._pending:
                if self._fatal is not None:
                    raise self._fatal
                left = deadline - time.time()
                if left <= 0:
                    raise TimeoutError(f"no response to {msg_type}")
                self._cond.wait(left)
            resp = self._pending.pop(req_id)
        self._last_rtt_ms = round((time.time() - t0) * 1000, 2)
        return resp

    def _request(self, msg_type: str, body: dict, *,
                 authenticated: bool = True, timeout: float = 10) -> dict:
        resp = self._request_frame(msg_type, body,
                                   authenticated=authenticated,
                                   timeout=timeout)
        if resp["type"] == "ERROR":
            self._errors_seen += 1
            raise LanternError(resp["body"])
        return resp["body"]

    def _handshake_request(self, msg_type: str, body: dict) -> dict:
        """Pre-AUTH / RESUME request returning the full response frame
        (handshake code needs the frame itself to verify a secured
        WELCOME's `mac` before trusting its body)."""
        resp = self._request_frame(msg_type, body, authenticated=False)
        if resp["type"] == "ERROR":
            self._errors_seen += 1
            raise LanternError(resp["body"])
        return resp

    def retry_last(self, timeout: float = 10) -> dict:
        """Resend the last request verbatim (same seq + req_id).

        Per the spec's retry semantics the server deduplicates on
        req_id: the cached response returns, the effect is not
        applied twice.
        """
        if self._fatal is not None:
            raise self._fatal
        if self._mode_error is not None:
            raise self._mode_error
        # Resend the stored frame byte-identically — in secured mode
        # that includes the original `mac`. The tag is NEVER recomputed
        # here: server dedup keys on req_id and must see the same frame.
        frame = self._last_request
        self._retries += 1
        self._frames_sent += 1
        self.sock.sendall(encode(frame))
        deadline = time.time() + timeout
        with self._cond:
            while frame["req_id"] not in self._pending:
                if self._fatal is not None:
                    raise self._fatal
                left = deadline - time.time()
                if left <= 0:
                    raise TimeoutError("no response to retry")
                self._cond.wait(left)
            resp = self._pending.pop(frame["req_id"])
        if resp["type"] == "ERROR":
            raise LanternError(resp["body"])
        return resp["body"]

    # -- protocol --------------------------------------------------------
    # -- mode adoption ---------------------------------------------------
    def _fail_mode(self, expected, declared, detail: str):
        """Mode error: drop without BYE (BYE is an authenticated frame
        on a session this client has just refused to trust), no
        fallback, no retry."""
        err = LanternModeError(expected, declared, detail)
        self._mode_error = err
        self._session_key = None
        self._integrity_active = False
        self.mode = None
        self.drop()
        raise err

    def _check_welcome_mode(self, body: dict, expected, *,
                            previous_mode: str | None = None) -> str:
        mode = body.get("mode")
        if mode not in (MODE_SECURED, MODE_UNSECURED):
            self._fail_mode(expected, mode,
                            "WELCOME carries no valid mode")
        features = body.get("features")
        if not isinstance(features, list):
            self._fail_mode(expected, mode,
                            "WELCOME carries no feature list")
        if (mode == MODE_SECURED) != (SECURE_FEATURE in features):
            self._fail_mode(
                expected, mode,
                f"mode inconsistent with features {sorted(features)}")
        if expected is not None and mode != expected:
            self._fail_mode(expected, mode, "mode mismatch")
        if previous_mode is not None and mode != previous_mode:
            self._fail_mode(expected, mode,
                            f"mode changed across resume (was "
                            f"{previous_mode})")
        return mode

    def _adopt_welcome(self, frame: dict, body: dict, mode: str) -> None:
        self.mode = mode
        self.mode_source = body.get("mode_source")
        self.session_features = frozenset(body.get("features") or [])
        self.session_id = body["session"]

    def hello(self, node_id: str, license_key: str | None = None,
              expected_mode: str | None = None) -> dict:
        expected = (_normalize_expected_mode(expected_mode)
                    if expected_mode is not None else self.expected_mode)
        # A fresh handshake starts clean: no key material, no fatal or
        # mode-error state carried over from a previous session.
        self._session_key = None
        self._integrity_active = False
        self._fatal = None
        self._mode_error = None
        self.mode = None
        self.mode_source = None
        self.session_features = frozenset()
        self.node_id = node_id
        hello_body = {"node_id": node_id}
        if license_key:
            hello_body["license_key"] = license_key
        challenge = self._request("HELLO", hello_body,
                                  authenticated=False)
        response = hashlib.sha256(
            f"{challenge['nonce']}:{self.secret}:{node_id}".encode()
        ).hexdigest()
        # The session key is derivable now (CHALLENGE carried the
        # nonce and session id); it is only adopted if WELCOME
        # declares secured mode AND its tag verifies under this key.
        candidate = None
        if challenge.get("session"):
            candidate = derive_session_key(self.secret, challenge["nonce"],
                                           node_id, challenge["session"])
        frame = self._handshake_request("AUTH", {"response": response})
        welcome = frame["body"]
        mode = self._check_welcome_mode(welcome, expected)
        if mode == MODE_SECURED:
            if candidate is None or not verify_mac(candidate, frame):
                self._integrity_failures += 1
                self.integrity_errors.append(
                    "integrity failure on WELCOME frame seq=0 "
                    f"req_id={frame.get('req_id')}")
                self._fatal = LanternIntegrityError(
                    "WELCOME failed integrity verification — "
                    "session closed")
                self.drop()
                raise self._fatal
            self._session_key = candidate
            self._tags_verified += 1
            self._integrity_active = True
        self._adopt_welcome(frame, welcome, mode)
        self.resume_token = welcome["resume_token"]
        self.seq = 0
        return welcome

    def resume(self) -> dict:
        if self._fatal is not None:
            raise self._fatal
        if self._mode_error is not None:
            raise self._mode_error
        previous_mode = self.mode
        old_key = self._session_key
        req_body = {"session": self.session_id,
                    "resume_token": self.resume_token}
        if previous_mode == MODE_SECURED:
            if old_key is None:
                raise LanternIntegrityError(
                    "secured session key not retained; cannot resume")
            # RESUME carries no frame `mac`; possession of the session
            # key is proven by the body field instead.
            req_body["resume_mac"] = compute_resume_mac(
                old_key, self.session_id, self.resume_token)
        # The resumed WELCOME is verified manually below (under the
        # rotated key), so the read loop must not verify it first.
        self._integrity_active = False
        try:
            frame = self._handshake_request("RESUME", req_body)
        except LanternError:
            self._session_key = None
            self.mode = None
            raise
        body = frame["body"]
        mode = self._check_welcome_mode(
            body, self.expected_mode, previous_mode=previous_mode)
        if mode == MODE_SECURED:
            new_token = body.get("resume_token")
            if not new_token:
                self._session_key = None
                self._fatal = LanternIntegrityError(
                    "secured resume WELCOME carried no rotated "
                    "resume token — session closed")
                self.drop()
                raise self._fatal
            new_key = derive_rekey(old_key, self.session_id, new_token)
            if not verify_mac(new_key, frame):
                self._integrity_failures += 1
                self.integrity_errors.append(
                    "integrity failure on WELCOME frame (resume) seq=0 "
                    f"req_id={frame.get('req_id')}")
                self._session_key = None
                self._fatal = LanternIntegrityError(
                    "resumed WELCOME failed integrity verification — "
                    "session closed")
                self.drop()
                raise self._fatal
            self._session_key = new_key
            self.resume_token = new_token
            self._tags_verified += 1
            self._integrity_active = True
        self._adopt_welcome(frame, body, mode)
        if mode == MODE_SECURED:
            self.resume_token = body["resume_token"]
        self.seq = body["next_seq"] - 1
        return body

    def telemetry(self, health_score: float = 100.0) -> dict:
        """Send a TELEMETRY report (spec section on client telemetry).

        Counters are the client's own: frames sent, errors seen,
        retries, last request latency, actions taken this session,
        and a self-reported health_score (0-100). The server stores
        the report and answers with a trust band.
        """
        return self._request("TELEMETRY", {
            "client_version": "lantern-client-1.1.0",
            "mode": self.mode,
            "node_id": self.node_id,
            "uptime_s": round(time.time() - self._started, 2),
            "frames_sent": self._frames_sent,
            "errors_seen": self._errors_seen,
            "retries": self._retries,
            "last_rtt_ms": self._last_rtt_ms,
            "actions": list(self._actions),
            "health_score": health_score,
        })

    def ping(self) -> dict:
        return self._request("PING", {})

    def subscribe(self, channel: str) -> dict:
        return self._request("SUBSCRIBE", {"channel": channel})

    def unsubscribe(self, channel: str) -> dict:
        return self._request("UNSUBSCRIBE", {"channel": channel})

    def publish(self, channel: str, payload: dict) -> dict:
        return self._request("PUBLISH", {"channel": channel,
                                         "payload": payload})

    def set(self, key: str, value: float) -> dict:
        return self._request("SET", {"key": key, "value": value})

    def get(self, key: str) -> dict:
        return self._request("GET", {"key": key})

    def query(self, channel: str | None = None, limit: int = 10) -> dict:
        body = {"limit": limit}
        if channel:
            body["channel"] = channel
        return self._request("QUERY", body)

    def snapshot(self) -> dict:
        return self._request("SNAPSHOT", {})

    def drop(self) -> None:
        """Simulate a network drop: close the socket without BYE.

        Secured-mode key material is deliberately RETAINED across a
        drop so resume() can prove possession with `resume_mac`; it is
        cleared on bye(), on a mode error, and on an integrity failure.
        """
        self._closed = True
        if self.sock:
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass

    def reconnect_and_resume(self) -> dict:
        self.connect()
        return self.resume()

    # -- kiln control (separate channel; see lantern.kilnlink) --------
    def connect_kiln(self, host: str | None = None, port: int = 9775):
        from .kilnlink import KilnLink
        self._kiln = KilnLink(host or self.host, port)
        return self._kiln.connect()

    def kiln_dial(self, value: float) -> dict:
        return self._kiln.call("DIAL", {"value": value})

    def kiln_fuel(self, value: float) -> dict:
        return self._kiln.call("FUEL", {"value": value})

    def kiln_door(self, open_: bool) -> dict:
        return self._kiln.call("DOOR", {"open": open_})

    def kiln_bake(self, action: str, load_id: str | None = None) -> dict:
        return self._kiln.call("LOAD", {"action": action,
                                        "load_id": load_id})

    def kiln_thermo(self) -> float:
        return self._kiln.thermo()

    def kiln_state(self) -> dict:
        return self._kiln.call("STATE", {})

    def bye(self) -> None:
        try:
            self._request("BYE", {})
        finally:
            self._session_key = None
            self._integrity_active = False
            self.drop()


def run_demo_session(host: str, port: int, node: str,
                     secret: str | None = None,
                     license_key: str | None = None,
                     expected_mode: str | None = None) -> list[str]:
    """A realistic multi-step session; returns transcript lines."""
    log: list[str] = []
    a = LanternClient(host, port, secret=secret, expected_mode=expected_mode)
    a.connect()
    w = a.hello(node, license_key=license_key)
    log.append(f"HELLO/AUTH ok session={w['session']} lease={w['lease_s']}s "
               f"mode={a.mode}")
    if a.mode == MODE_UNSECURED:
        log.append("WARNING: session is UNSECURED — frames carry no "
                   "integrity tag")
    a.subscribe("relay/site-a/telemetry")
    log.append("SUBSCRIBE relay/site-a/telemetry -> SUBACK")
    a.set("sample_interval_s", 5)
    log.append("SET sample_interval_s=5 -> SETACK")
    ack = a.publish("relay/site-a/telemetry",
                    {"raw_value": 42.0, "ambient": 21.5, "unit": "kPa"})
    log.append(f"PUBLISH raw=42.0 -> PUBACK compensated={ack.get('compensated')}")
    dup = a.retry_last()
    log.append(f"RETRY same req_id -> duplicate={dup.get('duplicate')} "
               f"(history must not grow)")
    b = LanternClient(host, port, secret=secret)
    b.connect()
    b.hello("feeder-2")
    b.publish("relay/site-a/telemetry", {"note": "feeder online"})
    time.sleep(0.3)
    log.append(f"DELIVER received by {node}: {len(a.deliveries)} frame(s)")
    rows = a.query("relay/site-a/telemetry")
    log.append(f"QUERY -> {len(rows['records'])} record(s) in history")
    tel = a.telemetry()
    log.append(f"TELEMETRY -> TELEMETRYACK trust_band={tel.get('trust_band')}")
    tel2 = b.telemetry()
    log.append(f"TELEMETRY (feeder-2) -> trust_band={tel2.get('trust_band')}")
    snap = a.snapshot()
    log.append(f"SNAPSHOT config={snap['config']} subs={snap['subscriptions']}")
    a.drop()
    time.sleep(0.3)
    w2 = a.reconnect_and_resume()
    log.append(f"DROP + RESUME -> resumed={w2.get('resumed')} "
               f"next_seq={w2.get('next_seq')}")
    if a.mode == MODE_UNSECURED:
        log.append("WARNING: session is UNSECURED — frames carry no "
                   "integrity tag")
    a.ping()
    log.append("PING after resume -> PONG")
    a.bye()
    b.bye()
    log.append("BYE -> BYEACK (both sessions)")
    return log


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="lantern-client")
    ap.add_argument("--host", default=os.environ.get("LANTERN_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("LANTERN_PORT", DEFAULT_PORT)))
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("session")
    s.add_argument("--node", default="pump-7")
    s.add_argument("--license-key",
                   default=os.environ.get("LANTERN_LICENSE_KEY"))
    s.add_argument("--expect-mode",
                   choices=["any", "secured", "unsecured"],
                   default=os.environ.get("LANTERN_EXPECT_MODE", "any"))
    p = sub.add_parser("probe-mce")
    p.add_argument("--values", default="0,25,50,75,100,150")
    p.add_argument("--ambient", type=float, default=20.0)
    args = ap.parse_args(argv)
    if args.cmd == "session":
        for line in run_demo_session(args.host, args.port, args.node,
                                     license_key=args.license_key,
                                     expected_mode=args.expect_mode):
            print(line)
    elif args.cmd == "probe-mce":
        c = LanternClient(args.host, args.port)
        c.connect()
        c.hello("probe-1")
        for raw in args.values.split(","):
            ack = c.publish("relay/probe/telemetry",
                            {"raw_value": float(raw), "ambient": args.ambient})
            print(f"raw={raw} ambient={args.ambient} "
                  f"compensated={ack.get('compensated')}")
        c.bye()


if __name__ == "__main__":
    main()

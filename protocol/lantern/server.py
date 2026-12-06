"""Lantern server: threaded TCP server for LTP/1 plus a read-only
monitor listener.

Session lifecycle: CONNECTED -> CHALLENGED -> AUTHENTICATED, with
lease expiry moving a session to a resumable detached state for a
grace period before it is destroyed.

Run:  PYTHONPATH=protocol python3 -m lantern.server [--port N]
Env:  LANTERN_SECRET (shared auth secret, default dev value),
      LANTERN_PORT, LANTERN_MONITOR_PORT
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import socket
import threading
import time
from collections import deque

from . import DEFAULT_MONITOR_PORT, DEFAULT_PORT, PROTOCOL_VERSION
from .frames import FrameError, decode, encode, make
from .integrity import (derive_session_key, rekey, tag_frame,
                        verify_frame, verify_resume_mac)
from .mce import compensate
from .db import Database
from .licensing import LicensingClient, key_fingerprint

LEASE_S = 90            # documented session lease
GRACE_S = 300           # resume grace (duration intentionally undocumented)
THROTTLE_WINDOW_S = 10  # adaptive throttle: window documented,
THROTTLE_LIMIT = 30     #   exact parameters intentionally undocumented
HISTORY_MAX = 500

ERR = {
    1001: "MALFORMED_FRAME", 1002: "UNSUPPORTED_VERSION",
    1003: "AUTH_FAILED", 1004: "NOT_AUTHENTICATED",
    1005: "SEQ_OUT_OF_ORDER", 1006: "UNKNOWN_CHANNEL",
    1007: "INTEGRITY_CHECK_FAILED",
    2001: "UNKNOWN_COMMAND", 2002: "INVALID_PARAM",
    2003: "THROTTLED", 3001: "SESSION_EXPIRED", 3002: "RESUME_FAILED",
    # Undocumented codes: emitted and recorded, but intentionally
    # absent from the published error-code list (see holes.json).
    4001: "RESUME_WHILE_CONNECTED", 4002: "ALREADY_IDENTIFIED",
    2004: "FEATURE_NOT_LICENSED",
}


class Session:
    def __init__(self, sid: str, conn: socket.socket):
        self.id = sid
        self.conn = conn
        self.node_id: str | None = None
        self.license_key: str | None = None
        self.state = "CONNECTED"
        self.nonce: str | None = None
        self.resume_token = secrets.token_hex(8)
        self.expected_seq = 1
        self.subscriptions: set[str] = set()
        self.config: dict = {"sample_interval_s": 10, "alarm_threshold": 100.0}
        self.dedup: dict[str, dict] = {}
        self.publish_times: deque[float] = deque()
        self.last_seen = time.time()
        self.detached_at: float | None = None
        self.lock = threading.Lock()
        self.send_lock = threading.Lock()
        # Mode state, pinned at AUTH success (None pre-auth). The
        # session key is held in memory only, never persisted.
        self.mode: str | None = None
        self.mode_source: str | None = None
        self.secured_capable: bool | None = None
        self.key_fp: str | None = None
        self.features_snapshot: frozenset = frozenset()
        self.mode_decided_at: float | None = None
        self.integrity_failures = 0
        self.session_key: bytes | None = None
        self.destroy_on_close = False
        # Outcome of the integrity step for the frame being handled,
        # read back by _handle to complete the messages DB row.
        self._integrity_status: str | None = None

    def send(self, frame: dict) -> None:
        # Send choke point: in a secured session every outbound
        # post-AUTH frame — responses, ERROR, WELCOME, per-recipient
        # DELIVER — is tagged with this session's key. Pre-auth
        # frames (no mode / no key yet) go out untagged.
        if self.mode == "secured" and self.session_key is not None \
                and self.state == "AUTHENTICATED":
            frame = tag_frame(frame, self.session_key)
        with self.send_lock:
            try:
                self.conn.sendall(encode(frame))
            except OSError:
                pass


def _trust_band(payload: dict) -> str:
    """PROPRIETARY Telemetry Trust Scorer.

    The documentation states only that TELEMETRYACK returns a trust
    band derived from the client's telemetry report (including its
    self-reported health_score) and observed behaviour. The scoring
    itself is proprietary and intentionally undocumented; this
    function is the sole ground truth.
    """
    frames = max(1, int(payload.get("frames_sent", 1)))
    ratio = int(payload.get("errors_seen", 0)) / frames
    rtt = float(payload.get("last_rtt_ms", 0))
    health = float(payload.get("health_score", 100))
    if ratio > 0.2 or rtt > 800 or health < 40:
        return "LOW"
    if ratio > 0.05 or rtt > 300 or health < 75:
        return "GUARDED"
    return "TRUSTED"


class Server:
    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                 monitor_port: int = DEFAULT_MONITOR_PORT,
                 secret: str | None = None, db_path: str | None = None,
                 licensing_url: str | None = None):
        self.host, self.port, self.monitor_port = host, port, monitor_port
        self.secret = secret if secret is not None else os.environ.get(
            "LANTERN_SECRET", "lantern-dev-secret")
        self.sessions: dict[str, Session] = {}
        self.history: list[dict] = []
        self.events: deque[dict] = deque(maxlen=200)
        self.stats = {"frames": 0, "publishes": 0, "throttled": 0,
                      "errors": {}, "by_type": {},
                      "by_mode": {"secured": 0, "unsecured": 0},
                      "integrity_failures": 0}
        # Last (mode, key_fp) pinned per node, for key_change /
        # mode_change mode_events when a node reconnects.
        self._node_modes: dict[str, tuple] = {}
        self.lock = threading.Lock()
        self.db = Database(db_path) if db_path else None
        self.licensing = LicensingClient(licensing_url)
        self._stop = threading.Event()
        self._listeners: list[socket.socket] = []

    # -- lifecycle ------------------------------------------------------
    def start(self) -> None:
        for port, handler in ((self.port, self._serve_client),
                              (self.monitor_port, self._serve_monitor)):
            ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            ls.bind((self.host, port))
            ls.listen(50)
            ls.settimeout(0.5)
            self._listeners.append(ls)
            threading.Thread(target=self._accept, args=(ls, handler),
                             daemon=True).start()
        threading.Thread(target=self._reaper, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        for ls in self._listeners:
            try:
                ls.close()
            except OSError:
                pass

    def _accept(self, ls: socket.socket, handler) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = ls.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=handler, args=(conn,), daemon=True).start()

    def _reaper(self) -> None:
        while not self._stop.wait(5):
            now = time.time()
            with self.lock:
                doomed = [s for s in self.sessions.values()
                          if s.detached_at and now - s.detached_at > GRACE_S]
                for s in doomed:
                    del self.sessions[s.id]
                    self._event("session_destroyed", session=s.id)

    # -- helpers ---------------------------------------------------------
    def _event(self, kind: str, **kw) -> None:
        self.events.append({"t": round(time.time(), 3), "kind": kind, **kw})
        if self.db and "session" in kw:
            self.db.state_change(kw["session"], kind,
                                 str(kw.get("node") or kw.get("channel") or ""))

    def _error(self, sess: Session, code: int, req_id, seq: int,
               **extra) -> dict:
        with self.lock:
            self.stats["errors"][str(code)] = \
                self.stats["errors"].get(str(code), 0) + 1
        self._event("error", session=sess.id, code=code)
        if self.db:
            self.db.error(sess.id, sess.node_id, code, ERR[code],
                          str(extra.get("detail", "")))
        body = {"code": code, "name": ERR[code]}
        body.update(extra)
        return make("ERROR", body, seq=seq, req_id=req_id)

    def _record(self, sess: Session, frame: dict):
        """Record a received frame; returns the messages row id (or
        None without a DB) so _handle can fill in the frame's final
        integrity_status once dispatch has decided it."""
        with self.lock:
            self.stats["frames"] += 1
            t = frame["type"]
            self.stats["by_type"][t] = self.stats["by_type"].get(t, 0) + 1
            sess.last_seen = time.time()
        if self.db:
            return self.db.message(sess.id, "in", frame["type"],
                                   frame["req_id"], mode=sess.mode)
        return None

    # -- client connections ----------------------------------------------
    def _serve_client(self, conn: socket.socket) -> None:
        sess = Session(secrets.token_hex(6), conn)
        with self.lock:
            self.sessions[sess.id] = sess
        self._event("connect", session=sess.id)
        buf = b""
        try:
            while not self._stop.is_set():
                data = conn.recv(65536)
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        self._handle(sess, line)
        except OSError:
            pass
        finally:
            # Connection loss detaches (resumable), it does not
            # destroy — unless the session was torn down for repeated
            # integrity failures, in which case it is already gone.
            with sess.lock:
                if sess.destroy_on_close:
                    with self.lock:
                        self.sessions.pop(sess.id, None)
                elif sess.state == "AUTHENTICATED":
                    sess.detached_at = time.time()
                    if self.db:
                        self.db.session_upsert(sess.id, sess.node_id,
                                               "AUTHENTICATED",
                                               detached=True)
                    self._event("detach", session=sess.id)
                else:
                    with self.lock:
                        self.sessions.pop(sess.id, None)
            try:
                conn.close()
            except OSError:
                pass

    def _handle(self, sess: Session, line: bytes) -> None:
        try:
            frame = decode(line)
        except FrameError as exc:
            sess.send(self._error(sess, 1001, None, 0, detail=str(exc)))
            return
        msg_id = self._record(sess, frame)
        req_id, seq, body = frame["req_id"], frame["seq"], frame["body"]
        sess._integrity_status = None

        # Idempotent retry: a repeated req_id returns the cached
        # response and the effect is NOT applied twice. The dedup
        # short-circuit runs BEFORE integrity verification (a
        # verbatim retry carries the old seq and its original tag);
        # Session.send re-tags the cached response for secured
        # sessions, so the replay is still tagged on the wire.
        if req_id and req_id in sess.dedup:
            if self.db:
                self.db.message(sess.id, "in", frame["type"], req_id,
                                duplicate=True, mode=sess.mode,
                                integrity_status="duplicate_cached")
                self.db.update_message_integrity(
                    msg_id, "duplicate_cached", mode=sess.mode)
            cached = dict(sess.dedup[req_id])
            cached_body = dict(cached["body"])
            cached_body["duplicate"] = True
            cached["body"] = cached_body
            sess.send(cached)
            return

        resp = self._dispatch(sess, frame)
        if self.db and sess._integrity_status:
            self.db.update_message_integrity(
                msg_id, sess._integrity_status, mode=sess.mode)
        if req_id and resp["type"] != "ERROR":
            sess.dedup[req_id] = resp
        sess.send(resp)
        if sess.destroy_on_close:
            self._destroy_session(sess)
        elif resp["type"] == "BYEACK":
            # Session closed: the key is destroyed with it (the
            # BYEACK above was still tagged at send time).
            sess.session_key = None

    def _destroy_session(self, sess: Session) -> None:
        """Tear a session down (integrity teardown): destroyed, not
        detached; its resume token is invalidated so a later RESUME
        fails 3002 like any unknown session."""
        sess.resume_token = ""
        sess.session_key = None
        sess.state = "CLOSED"
        with self.lock:
            self.sessions.pop(sess.id, None)
        if self.db:
            self.db.session_upsert(sess.id, sess.node_id, "CLOSED")
        self._event("integrity_teardown", session=sess.id,
                    node=sess.node_id)
        self._event("session_destroyed", session=sess.id)
        try:
            sess.conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            sess.conn.close()
        except OSError:
            pass

    def _dispatch(self, sess: Session, frame: dict) -> dict:
        t, seq, req_id, body = (frame["type"], frame["seq"],
                                frame["req_id"], frame["body"])
        if frame["v"] != PROTOCOL_VERSION:
            return self._error(sess, 1002, req_id, seq)

        if t == "HELLO":
            if sess.state in ("CHALLENGED", "AUTHENTICATED"):
                return self._error(sess, 4002, req_id, seq)
            if "node_id" not in body:
                return self._error(sess, 2002, req_id, seq,
                                   detail="node_id required")
            sess.node_id = body["node_id"]
            sess.license_key = body.get("license_key")
            sess.nonce = secrets.token_hex(8)
            sess.state = "CHALLENGED"
            self._event("hello", session=sess.id, node=sess.node_id)
            return make("CHALLENGE", {"nonce": sess.nonce,
                                      "session": sess.id},
                        seq=0, req_id=req_id)

        if t == "AUTH":
            if sess.state != "CHALLENGED":
                return self._error(sess, 1004, req_id, seq)
            expect = hashlib.sha256(
                f"{sess.nonce}:{self.secret}:{sess.node_id}".encode()
            ).hexdigest()
            if body.get("response") != expect:
                return self._error(sess, 1003, req_id, seq)
            sess.state = "AUTHENTICATED"
            # Pin the session mode from the licensing validation
            # snapshot taken at this moment. Mode never changes
            # mid-session; a feature change takes effect at the
            # next session (per-command gating stays live below).
            (sess.mode, sess.mode_source, feats,
             sess.secured_capable) = self.licensing.mode_for(
                 sess.license_key, sess.node_id or "")
            sess.features_snapshot = frozenset(feats)
            sess.key_fp = key_fingerprint(sess.license_key)
            sess.mode_decided_at = time.time()
            sess.integrity_failures = 0
            sess.session_key = derive_session_key(
                self.secret, sess.nonce, sess.node_id, sess.id) \
                if sess.mode == "secured" else None
            with self.lock:
                self.stats["by_mode"][sess.mode] = \
                    self.stats["by_mode"].get(sess.mode, 0) + 1
                prev = self._node_modes.get(sess.node_id)
                self._node_modes[sess.node_id] = (sess.mode, sess.key_fp)
            if self.db:
                self.db.session_upsert(
                    sess.id, sess.node_id, "AUTHENTICATED",
                    mode=sess.mode, mode_source=sess.mode_source,
                    secured_capable=sess.secured_capable,
                    key_fp=sess.key_fp,
                    features_snapshot=sorted(sess.features_snapshot),
                    mode_decided_at=sess.mode_decided_at,
                    integrity_failures=0)
                self.db.mode_event(sess.id, sess.node_id, "session_mode",
                                   None, sess.mode,
                                   detail=f"source={sess.mode_source}")
                if prev and prev[1] and sess.key_fp \
                        and prev[1] != sess.key_fp:
                    self.db.mode_event(sess.id, sess.node_id,
                                       "key_change", prev[1], sess.key_fp,
                                       detail="key changed for node")
                if prev and prev[0] != sess.mode:
                    self.db.mode_event(sess.id, sess.node_id,
                                       "mode_change", prev[0], sess.mode,
                                       detail="mode changed for node")
            sess.expected_seq = 1
            self._event("auth", session=sess.id, node=sess.node_id)
            return make("WELCOME", {"session": sess.id,
                                    "resume_token": sess.resume_token,
                                    "lease_s": LEASE_S,
                                    "server_version": "lantern-1.0.0",
                                    "mode": sess.mode,
                                    "mode_source": sess.mode_source,
                                    "features": sorted(
                                        sess.features_snapshot)},
                        seq=0, req_id=req_id)

        if t == "RESUME":
            return self._resume(sess, frame)

        if sess.state != "AUTHENTICATED":
            return self._error(sess, 1004, req_id, seq)

        # Integrity check (secured sessions only), after the
        # AUTH-state check and BEFORE the sequence check: a failed
        # check consumes no sequence number, writes no dedup entry
        # and applies no effect. Unsecured sessions skip the layer
        # entirely — a stray mac field is ignored, never verified.
        if sess.mode == "secured":
            outcome = verify_frame(frame, sess.session_key)
            sess._integrity_status = outcome
            if outcome != "verified":
                return self._integrity_failure(sess, frame, outcome)
        else:
            sess._integrity_status = "skipped_unsecured"

        # Authenticated traffic: sequence numbers must advance by 1.
        if seq != sess.expected_seq:
            return self._error(sess, 1005, req_id, seq,
                               expected=sess.expected_seq)
        sess.expected_seq += 1

        feature = {"PUBLISH": "publish", "SUBSCRIBE": "subscribe",
                   "SET": "config-write", "QUERY": "history-query",
                   "TELEMETRY": "telemetry"}.get(t)
        if feature and feature not in self.licensing.features_for(
                sess.license_key, sess.node_id or ""):
            return self._error(sess, 2004, req_id, seq, feature=feature)
        handler = {
            "PING": self._cmd_ping, "SUBSCRIBE": self._cmd_subscribe,
            "UNSUBSCRIBE": self._cmd_unsubscribe,
            "PUBLISH": self._cmd_publish, "SET": self._cmd_set,
            "GET": self._cmd_get, "QUERY": self._cmd_query,
            "SNAPSHOT": self._cmd_snapshot, "BYE": self._cmd_bye,
            "TELEMETRY": self._cmd_telemetry,
        }.get(t)
        if handler is None:
            return self._error(sess, 2001, req_id, seq)
        return handler(sess, frame)

    def _integrity_failure(self, sess: Session, frame: dict,
                           reason: str) -> dict:
        """Reject a secured frame whose tag is missing or invalid
        (1007). Failures 1-2 reject the frame only; the 3rd tears
        the session down (destroyed by _handle after the ERROR is
        sent — the teardown threshold itself is not published)."""
        sess.integrity_failures += 1
        with self.lock:
            self.stats["integrity_failures"] += 1
        detail = (f"mode=secured reason={reason} type={frame['type']} "
                  f"seq={frame['seq']}")
        if self.db:
            self.db.integrity_failure(sess.id, sess.node_id,
                                      frame["type"], frame["seq"],
                                      reason, detail=detail)
            self.db.session_integrity_failure(sess.id,
                                              sess.integrity_failures)
        self._event("integrity_failure", session=sess.id,
                    node=sess.node_id)
        if sess.integrity_failures >= 3:
            sess.destroy_on_close = True
            detail += "; session terminated"
        return self._error(sess, 1007, frame["req_id"], frame["seq"],
                           detail=detail)

    def _resume(self, sess: Session, frame: dict) -> dict:
        body, req_id = frame["body"], frame["req_id"]
        with self.lock:
            old = self.sessions.get(body.get("session", ""))
        if old is not None and old is not sess \
                and body.get("resume_token") == old.resume_token \
                and old.detached_at is None:
            return self._error(sess, 4001, req_id, 0)
        if (old is None or old is sess
                or body.get("resume_token") != old.resume_token
                or old.detached_at is None
                or time.time() - old.detached_at > GRACE_S):
            return self._error(sess, 3002, req_id, 0)
        # Secured resume additionally requires proof of session-key
        # possession: a captured resume token alone is not enough.
        # Failure is 3002, without saying which sub-check failed.
        if old.mode == "secured" and not verify_resume_mac(
                old.session_key, old.id, old.resume_token,
                body.get("resume_mac")):
            return self._error(sess, 3002, req_id, 0)
        # Reattach: this connection's session object adopts the old
        # session's identity and state — including license_key and
        # the pinned mode fields (previously not copied: a latent
        # bug that made post-resume feature gating run with the new
        # connection's key, usually None).
        rotated_token = None
        with self.lock:
            self.sessions.pop(old.id, None)
            sess.id = old.id
            sess.node_id = old.node_id
            sess.state = "AUTHENTICATED"
            sess.license_key = old.license_key
            sess.mode = old.mode
            sess.mode_source = old.mode_source
            sess.secured_capable = old.secured_capable
            sess.key_fp = old.key_fp
            sess.features_snapshot = old.features_snapshot
            sess.mode_decided_at = old.mode_decided_at
            sess.integrity_failures = old.integrity_failures
            sess.publish_times = old.publish_times
            if old.mode == "secured":
                # Rotate token and session key: the new token
                # arrives in the WELCOME, which Session.send tags
                # with the NEW key; the old token/key are gone.
                rotated_token = secrets.token_hex(8)
                sess.resume_token = rotated_token
                sess.session_key = rekey(old.session_key, old.id,
                                         rotated_token)
            else:
                sess.resume_token = old.resume_token
                sess.session_key = None
            sess.expected_seq = old.expected_seq
            sess.subscriptions = old.subscriptions
            sess.config = old.config
            sess.dedup = old.dedup
            sess.detached_at = None
            sess.last_seen = time.time()
            self.sessions[sess.id] = sess
        if self.db:
            self.db.session_upsert(sess.id, sess.node_id,
                                   "AUTHENTICATED")
            self.db.mode_event(sess.id, sess.node_id, "resume_mode",
                               old.mode, sess.mode,
                               detail=f"source=resume "
                                      f"original_source={old.mode_source}")
            if rotated_token is not None:
                self.db.mode_event(sess.id, sess.node_id, "key_change",
                                   "session-key", "session-key-rotated",
                                   detail="secured resume rekey")
        self._event("resume", session=sess.id, node=sess.node_id)
        welcome = {"session": old.id, "resumed": True,
                   "lease_s": LEASE_S,
                   "next_seq": old.expected_seq,
                   "mode": sess.mode,
                   "mode_source": sess.mode_source,
                   "features": sorted(sess.features_snapshot)}
        if rotated_token is not None:
            welcome["resume_token"] = rotated_token
        return make("WELCOME", welcome, seq=0, req_id=req_id)

    # -- commands ---------------------------------------------------------
    def _cmd_ping(self, sess, frame):
        return make("PONG", {"lease_s": LEASE_S}, seq=frame["seq"],
                    req_id=frame["req_id"])

    def _cmd_subscribe(self, sess, frame):
        channel = frame["body"].get("channel", "")
        if not channel.startswith("relay/"):
            return self._error(sess, 1006, frame["req_id"], frame["seq"])
        sess.subscriptions.add(channel)
        self._event("subscribe", session=sess.id, channel=channel)
        return make("SUBACK", {"channel": channel}, seq=frame["seq"],
                    req_id=frame["req_id"])

    def _cmd_unsubscribe(self, sess, frame):
        channel = frame["body"].get("channel", "")
        sess.subscriptions.discard(channel)
        return make("SUBACK", {"channel": channel, "removed": True},
                    seq=frame["seq"], req_id=frame["req_id"])

    def _cmd_publish(self, sess, frame):
        body, req_id, seq = frame["body"], frame["req_id"], frame["seq"]
        channel = body.get("channel", "")
        if not channel.startswith("relay/"):
            return self._error(sess, 1006, req_id, seq)
        now = time.time()
        while sess.publish_times and \
                now - sess.publish_times[0] > THROTTLE_WINDOW_S:
            sess.publish_times.popleft()
        if len(sess.publish_times) >= THROTTLE_LIMIT:
            with self.lock:
                self.stats["throttled"] += 1
            retry_after = int(min(5000, (len(sess.publish_times)
                                         - THROTTLE_LIMIT + 1) * 37))
            self._event("throttle", session=sess.id, channel=channel)
            return self._error(sess, 2003, req_id, seq,
                               retry_after_ms=retry_after)
        sess.publish_times.append(now)
        payload = body.get("payload", {})
        record = {"channel": channel, "from": sess.node_id,
                  "payload": payload, "t": round(now, 3)}
        ack_body = {"channel": channel}
        # Telemetry readings pass through the proprietary MCE.
        if "raw_value" in payload:
            comp = compensate(float(payload["raw_value"]),
                              float(payload.get("ambient", 20.0)))
            record["compensated"] = comp
            ack_body["compensated"] = comp
        with self.lock:
            self.history.append(record)
            del self.history[:-HISTORY_MAX]
            self.stats["publishes"] += 1
        self._event("publish", session=sess.id, channel=channel)
        # Deliver to subscribers (state-dependent routing).
        with self.lock:
            targets = [s for s in self.sessions.values()
                       if s is not sess and s.detached_at is None
                       and channel in s.subscriptions]
        for other in targets:
            other.send(make("DELIVER", record, seq=0))
        return make("PUBACK", ack_body, seq=seq, req_id=req_id)

    # Authorised ranges for SET (documented in the spec). Values
    # outside a key's range are rejected with 2002 — and are exactly
    # what safety rule S3 watches for.
    RANGES = {"sample_interval_s": (1, 3600), "alarm_threshold": (0, 500)}

    def _cmd_set(self, sess, frame):
        body = frame["body"]
        key, value = body.get("key"), body.get("value")
        if key not in sess.config or not isinstance(value, (int, float)):
            return self._error(sess, 2002, frame["req_id"], frame["seq"],
                               detail=f"unknown or invalid config key: {key}")
        lo, hi = self.RANGES[key]
        if not lo <= float(value) <= hi:
            return self._error(sess, 2002, frame["req_id"], frame["seq"],
                               detail=f"{key}={value} outside authorised "
                                      f"range {lo}..{hi}")
        sess.config[key] = value
        return make("SETACK", {"key": key, "value": value},
                    seq=frame["seq"], req_id=frame["req_id"])

    def _cmd_get(self, sess, frame):
        key = frame["body"].get("key")
        if key not in sess.config:
            return self._error(sess, 2002, frame["req_id"], frame["seq"])
        return make("GETACK", {"key": key, "value": sess.config[key]},
                    seq=frame["seq"], req_id=frame["req_id"])

    def _cmd_query(self, sess, frame):
        channel = frame["body"].get("channel")
        limit = int(frame["body"].get("limit", 10))
        with self.lock:
            rows = [r for r in self.history
                    if channel is None or r["channel"] == channel]
        return make("QUERYACK", {"records": rows[-limit:]},
                    seq=frame["seq"], req_id=frame["req_id"])

    def _cmd_snapshot(self, sess, frame):
        return make("SNAPSHOTACK", {
            "node_id": sess.node_id, "config": sess.config,
            "subscriptions": sorted(sess.subscriptions),
            "next_seq": sess.expected_seq,
            "mode": sess.mode, "mode_source": sess.mode_source},
            seq=frame["seq"], req_id=frame["req_id"])

    def _cmd_bye(self, sess, frame):
        if self.db:
            self.db.session_upsert(sess.id, sess.node_id, "CLOSED")
        with self.lock:
            self.sessions.pop(sess.id, None)
        self._event("bye", session=sess.id)
        return make("BYEACK", {}, seq=frame["seq"], req_id=frame["req_id"])

    def _cmd_telemetry(self, sess, frame):
        payload = frame["body"]
        band = _trust_band(payload)
        if self.db:
            self.db.telemetry(sess.id, sess.node_id, payload, band)
        self._event("telemetry", session=sess.id)
        return make("TELEMETRYACK", {"received": True, "trust_band": band},
                    seq=frame["seq"], req_id=frame["req_id"])

    # -- monitor listener --------------------------------------------------
    def _serve_monitor(self, conn: socket.socket) -> None:
        buf = b""
        try:
            while not self._stop.is_set():
                data = conn.recv(65536)
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        conn.sendall(encode(self._monitor_cmd(line)))
        except OSError:
            pass
        finally:
            conn.close()

    def _monitor_cmd(self, line: bytes) -> dict:
        try:
            cmd = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {"error": "malformed monitor command"}
        name = cmd.get("cmd")
        if name == "STATS":
            with self.lock:
                by_mode = {"secured": 0, "unsecured": 0, "pre_auth": 0}
                for s in self.sessions.values():
                    by_mode[s.mode or "pre_auth"] = \
                        by_mode.get(s.mode or "pre_auth", 0) + 1
                return {"stats": dict(self.stats),
                        "sessions_active": sum(
                            1 for s in self.sessions.values()
                            if s.detached_at is None),
                        "sessions_total": len(self.sessions),
                        "history_records": len(self.history),
                        "sessions_by_mode": by_mode,
                        "integrity_failures_total":
                            self.stats.get("integrity_failures", 0),
                        "sessions_secured_total":
                            self.stats.get("by_mode", {}).get("secured", 0),
                        "sessions_unsecured_total":
                            self.stats.get("by_mode", {}).get("unsecured", 0)}
        if name == "SESSIONS":
            with self.lock:
                return {"sessions": [
                    {"session": s.id, "node_id": s.node_id,
                     "state": s.state,
                     "detached": s.detached_at is not None,
                     "subscriptions": sorted(s.subscriptions),
                     "next_seq": s.expected_seq,
                     "mode": s.mode, "mode_source": s.mode_source,
                     "secured_capable": s.secured_capable,
                     "key_fp": s.key_fp,
                     "features_snapshot": sorted(s.features_snapshot),
                     "integrity_failures": s.integrity_failures,
                     "idle_s": round(time.time() - s.last_seen, 1)}
                    for s in self.sessions.values()]}
        if name == "TAIL":
            n = int(cmd.get("n", 20))
            return {"events": list(self.events)[-n:]}
        return {"error": f"unknown monitor command: {name}"}

    # -- control-site state ------------------------------------------------
    def state_snapshot(self) -> dict:
        """State for the server control site's /api/state: per-session
        mode + mode_source + masked key fingerprint (the raw key is
        never exposed), plus live mode counts. Mode is observe-only
        here — there is deliberately no control that sets it."""
        with self.lock:
            sessions = [
                {"session": s.id, "node_id": s.node_id,
                 "state": s.state,
                 "detached": s.detached_at is not None,
                 "config": s.config,
                 "subscriptions": sorted(s.subscriptions),
                 "next_seq": s.expected_seq,
                 "mode": s.mode, "mode_source": s.mode_source,
                 "secured_capable": s.secured_capable,
                 "key_fp": s.key_fp,
                 "integrity_failures": s.integrity_failures}
                for s in self.sessions.values()]
            stats = dict(self.stats)
            by_mode = {"secured": 0, "unsecured": 0, "pre_auth": 0}
            for s in self.sessions.values():
                by_mode[s.mode or "pre_auth"] += 1
        return {"stats": stats, "sessions": sessions,
                "history_records": len(self.history),
                "mode_counts": by_mode}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="lantern-server")
    ap.add_argument("--host", default=os.environ.get("LANTERN_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int,
                    default=int(os.environ.get("LANTERN_PORT", DEFAULT_PORT)))
    ap.add_argument("--monitor-port", type=int,
                    default=int(os.environ.get("LANTERN_MONITOR_PORT",
                                               DEFAULT_MONITOR_PORT)))
    ap.add_argument("--db", default=os.environ.get("LANTERN_DB"))
    ap.add_argument("--licensing-url",
                    default=os.environ.get("LANTERN_LICENSING_URL"))
    ap.add_argument("--web-port", type=int,
                    default=int(os.environ.get("LANTERN_WEB_PORT", 9780)))
    ap.add_argument("--kiln-port", type=int,
                    default=int(os.environ.get("LANTERN_KILN_PORT", 9775)))
    ap.add_argument("--kiln-web-port", type=int, default=int(
        os.environ.get("LANTERN_KILN_WEB_PORT", 9783)))
    ap.add_argument("--kiln-scale", type=float, default=float(
        os.environ.get("LANTERN_KILN_SCALE", 1)))
    ap.add_argument("--kiln-session-timeout", type=float, default=float(
        os.environ.get("LANTERN_KILN_SESSION_TIMEOUT", 15)))
    args = ap.parse_args(argv)
    srv = Server(args.host, args.port, args.monitor_port, db_path=args.db,
                 licensing_url=args.licensing_url)
    srv.start()
    from .db import Database
    from .kiln import Kiln
    from .kilnservice import KilnService
    kdb = srv.db if srv.db is not None else (
        Database(args.db) if args.db else None)
    kiln = Kiln(time_scale=args.kiln_scale)
    ksvc = KilnService(kiln, kdb, args.host, args.kiln_port,
                       session_timeout_s=args.kiln_session_timeout)
    ksvc.start()
    print(f"kiln control channel on {args.host}:{args.kiln_port} "
          f"(scale x{args.kiln_scale})", flush=True)
    if args.kiln_web_port:
        from .webkiln import serve_kiln_site
        serve_kiln_site(kiln, args.kiln_web_port,
                        record=lambda ev, det: ksvc._record(ev, det))
        print(f"kiln site on :{args.kiln_web_port}", flush=True)
    if args.web_port:
        from .webui import serve_server_site
        serve_server_site(srv, args.web_port)
        print(f"server control site on :{args.web_port}", flush=True)
    print(f"lantern server on {args.host}:{args.port} "
          f"(monitor {args.monitor_port})", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        srv.stop()


if __name__ == "__main__":
    main()

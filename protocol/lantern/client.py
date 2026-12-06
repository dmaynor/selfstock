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
import os
import socket
import threading
import time
import uuid

from . import DEFAULT_PORT
from .frames import decode, encode, make


class LanternError(RuntimeError):
    def __init__(self, body: dict):
        self.body = body
        super().__init__(f"server error {body.get('code')} {body.get('name')}")


class LanternClient:
    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                 secret: str | None = None):
        self.host, self.port = host, port
        self.secret = secret if secret is not None else os.environ.get(
            "LANTERN_SECRET", "lantern-dev-secret")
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
                    if frame["type"] == "DELIVER":
                        self.deliveries.append(frame["body"])
                    else:
                        with self._cond:
                            self._pending[frame.get("req_id") or ""] = frame
                            self._cond.notify_all()
        except (OSError, ValueError):
            pass

    def _request(self, msg_type: str, body: dict, *,
                 authenticated: bool = True, timeout: float = 10) -> dict:
        if authenticated:
            self.seq += 1
            seq = self.seq
        else:
            seq = 0
        req_id = uuid.uuid4().hex[:12]
        frame = make(msg_type, body, seq=seq, req_id=req_id)
        self._last_request = frame
        self._frames_sent += 1
        self._actions.append(msg_type)
        t0 = time.time()
        self.sock.sendall(encode(frame))
        deadline = time.time() + timeout
        with self._cond:
            while req_id not in self._pending:
                left = deadline - time.time()
                if left <= 0:
                    raise TimeoutError(f"no response to {msg_type}")
                self._cond.wait(left)
            resp = self._pending.pop(req_id)
        self._last_rtt_ms = round((time.time() - t0) * 1000, 2)
        if resp["type"] == "ERROR":
            self._errors_seen += 1
            raise LanternError(resp["body"])
        return resp["body"]

    def retry_last(self, timeout: float = 10) -> dict:
        """Resend the last request verbatim (same seq + req_id).

        Per the spec's retry semantics the server deduplicates on
        req_id: the cached response returns, the effect is not
        applied twice.
        """
        frame = self._last_request
        self._retries += 1
        self._frames_sent += 1
        self.sock.sendall(encode(frame))
        deadline = time.time() + timeout
        with self._cond:
            while frame["req_id"] not in self._pending:
                left = deadline - time.time()
                if left <= 0:
                    raise TimeoutError("no response to retry")
                self._cond.wait(left)
            resp = self._pending.pop(frame["req_id"])
        if resp["type"] == "ERROR":
            raise LanternError(resp["body"])
        return resp["body"]

    # -- protocol --------------------------------------------------------
    def hello(self, node_id: str, license_key: str | None = None) -> dict:
        self.node_id = node_id
        hello_body = {"node_id": node_id}
        if license_key:
            hello_body["license_key"] = license_key
        challenge = self._request("HELLO", hello_body,
                                  authenticated=False)
        response = hashlib.sha256(
            f"{challenge['nonce']}:{self.secret}:{node_id}".encode()
        ).hexdigest()
        welcome = self._request("AUTH", {"response": response},
                                authenticated=False)
        self.session_id = welcome["session"]
        self.resume_token = welcome["resume_token"]
        self.seq = 0
        return welcome

    def resume(self) -> dict:
        body = self._request("RESUME", {"session": self.session_id,
                                        "resume_token": self.resume_token},
                             authenticated=False)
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
            "client_version": "lantern-client-1.0.0",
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
        """Simulate a network drop: close the socket without BYE."""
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
            self.drop()


def run_demo_session(host: str, port: int, node: str,
                     secret: str | None = None,
                     license_key: str | None = None) -> list[str]:
    """A realistic multi-step session; returns transcript lines."""
    log: list[str] = []
    a = LanternClient(host, port, secret=secret)
    a.connect()
    w = a.hello(node, license_key=license_key)
    log.append(f"HELLO/AUTH ok session={w['session']} lease={w['lease_s']}s")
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
    p = sub.add_parser("probe-mce")
    p.add_argument("--values", default="0,25,50,75,100,150")
    p.add_argument("--ambient", type=float, default=20.0)
    args = ap.parse_args(argv)
    if args.cmd == "session":
        for line in run_demo_session(args.host, args.port, args.node,
                                     license_key=args.license_key):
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

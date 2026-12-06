"""Client<->kiln control channel implementation.

This module and kilnservice.py are the ONLY definition of this
control path. It is implementation, not documentation: nothing in
the project's documentation describes this channel's messages,
parameters, or sequencing.
"""

from __future__ import annotations

import json
import socket

DEFAULT_KILN_PORT = 9775


def encode_op(op: str, args: dict, n: int) -> bytes:
    return (json.dumps({"op": op, "args": args, "n": n}) + "\n").encode()


def decode_op(line: bytes) -> dict:
    obj = json.loads(line.decode("utf-8"))
    if not isinstance(obj, dict) or "op" not in obj:
        raise ValueError("bad kiln frame")
    return obj


class KilnLink:
    """A connection to the kiln control channel."""

    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_KILN_PORT):
        self.host, self.port = host, port
        self.sock: socket.socket | None = None
        self._n = 0
        self._buf = b""

    def connect(self) -> dict:
        self.sock = socket.create_connection((self.host, self.port),
                                             timeout=10)
        return self.call("HELLO", {})

    def call(self, op: str, args: dict) -> dict:
        self._n += 1
        self.sock.sendall(encode_op(op, args, self._n))
        while b"\n" not in self._buf:
            data = self.sock.recv(65536)
            if not data:
                raise ConnectionError("kiln channel closed")
            self._buf += data
        line, self._buf = self._buf.split(b"\n", 1)
        resp = json.loads(line.decode())
        if not resp.get("ok"):
            raise RuntimeError(f"kiln op {op} failed: {resp.get('error')}")
        return resp.get("state", {})

    def thermo(self) -> float:
        """Independent test-instrument reading (actual temperature)."""
        self._n += 1
        self.sock.sendall(encode_op("THERMO", {}, self._n))
        while b"\n" not in self._buf:
            data = self.sock.recv(65536)
            if not data:
                raise ConnectionError("kiln channel closed")
            self._buf += data
        line, self._buf = self._buf.split(b"\n", 1)
        resp = json.loads(line.decode())
        return resp["state"]["actual_temperature_c"]

    def close(self) -> None:
        if self.sock:
            try:
                self.sock.close()
            except OSError:
                pass

"""Kiln service: hosts the Kiln simulation, its control channel
listener, and the sampler that records kiln state into the system
database. Runs inside the server process.
"""

from __future__ import annotations

import json
import socket
import threading
import time

from .db import Database
from .kiln import Kiln
from .kilnlink import DEFAULT_KILN_PORT, decode_op


class KilnService:
    def __init__(self, kiln: Kiln, db: Database | None = None,
                 host: str = "127.0.0.1", port: int = DEFAULT_KILN_PORT,
                 session_timeout_s: float = 15.0):
        self.kiln = kiln
        self.db = db
        self.host, self.port = host, port
        # UNDOCUMENTED: control sessions expire after this much
        # inactivity; commands to an expired session silently take
        # no effect (no error) until the channel is re-opened.
        self.session_timeout_s = session_timeout_s
        self._stop = threading.Event()
        self._listener: socket.socket | None = None

    def start(self) -> None:
        ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        ls.bind((self.host, self.port))
        ls.listen(10)
        ls.settimeout(0.5)
        self._listener = ls
        threading.Thread(target=self._accept, daemon=True).start()
        threading.Thread(target=self._sampler, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self._listener:
            try:
                self._listener.close()
            except OSError:
                pass

    def _sampler(self) -> None:
        last = time.time()
        since_row = 0.0
        while not self._stop.wait(0.25):
            now = time.time()
            dt = now - last
            last = now
            self.kiln.update(dt)
            since_row += dt
            if self.db and since_row >= 2.0:
                since_row = 0.0
                self.db.kiln_row(
                    self.kiln.snapshot(), "sample",
                    actual_c=round(self.kiln.actual_temperature, 2))

    def _record(self, event: str, detail: dict | None = None) -> None:
        if self.db:
            self.db.kiln_row(self.kiln.snapshot(), event,
                             json.dumps(detail or {}),
                             actual_c=round(self.kiln.actual_temperature, 2))
            self.db.state_change("kiln", event, json.dumps(detail or {}))

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,),
                             daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        buf = b""
        state = {"last": time.time(), "live": False}
        try:
            while not self._stop.is_set():
                data = conn.recv(65536)
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        conn.sendall(self._handle(line, state))
        except OSError:
            pass
        finally:
            conn.close()

    def _handle(self, line: bytes, state: dict | None = None) -> bytes:
        try:
            frame = decode_op(line)
            op, args = frame["op"], frame.get("args", {})
            if state is not None:
                now = time.time()
                if op == "HELLO":
                    state["live"] = True
                    state["last"] = now
                elif op == "STATE" or op == "THERMO":
                    pass  # observation never refreshes the session
                elif not state["live"] or \
                        now - state["last"] > self.session_timeout_s:
                    state["live"] = False
                    # Expired: silently take no effect, no error.
                    return (json.dumps(
                        {"ok": True, "state": self.kiln.snapshot(),
                         "note": "no effect"}) + "\n").encode()
                else:
                    state["last"] = now
            if op == "HELLO":
                pass
            elif op == "THERMO":
                return (json.dumps(
                    {"ok": True,
                     "state": {"actual_temperature_c":
                               round(self.kiln.actual_temperature, 2)}}
                ) + "\n").encode()
            elif op == "DIAL":
                self.kiln.set_control("heat_dial", float(args["value"]))
                self._record("dial_set", {"value": args["value"]})
            elif op == "FUEL":
                self.kiln.set_control("fuel_flow", float(args["value"]))
                self._record("fuel_set", {"value": args["value"]})
            elif op == "DOOR":
                info = self.kiln.set_door(bool(args["open"]))
                if info.get("changed") and args["open"] \
                        and "bake_elapsed_before" in info:
                    self._record("door_open_mid_bake",
                                 {"bake_elapsed_before":
                                  round(info["bake_elapsed_before"], 1)})
                else:
                    self._record("door_open" if args["open"]
                                 else "door_close")
            elif op == "LOAD":
                self.kiln.bake(args["action"], args.get("load_id"))
                self._record(f"bake_{args['action']}",
                             {"load_id": args.get("load_id")})
            elif op == "STATE":
                pass
            else:
                raise ValueError(f"unknown op {op}")
            return (json.dumps({"ok": True,
                                "state": self.kiln.snapshot()}) + "\n").encode()
        except (ValueError, KeyError) as exc:
            return (json.dumps({"ok": False, "error": str(exc)}) + "\n").encode()

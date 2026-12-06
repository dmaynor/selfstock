"""Lantern monitor CLI — read-only observer of a running server.

Talks to the server's monitor listener (a separate TCP port accepting
single-line JSON commands: STATS, SESSIONS, TAIL). The monitor cannot
mutate protocol state; it only reports.

  python3 -m lantern.monitor stats
  python3 -m lantern.monitor sessions
  python3 -m lantern.monitor tail --n 20
  python3 -m lantern.monitor watch --interval 2
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import time

from . import DEFAULT_MONITOR_PORT


def query(host: str, port: int, cmd: dict) -> dict:
    with socket.create_connection((host, port), timeout=10) as sock:
        sock.sendall(json.dumps(cmd).encode() + b"\n")
        buf = b""
        while b"\n" not in buf:
            data = sock.recv(65536)
            if not data:
                break
            buf += data
    return json.loads(buf.split(b"\n", 1)[0].decode())


def render_stats(host: str, port: int) -> str:
    out = query(host, port, {"cmd": "STATS"})
    s = out["stats"]
    lines = [
        "== Lantern monitor ==",
        f"sessions: {out['sessions_active']} active / "
        f"{out['sessions_total']} known   history: {out['history_records']}",
        f"frames: {s['frames']}  publishes: {s['publishes']}  "
        f"throttled: {s['throttled']}",
        f"by type: {json.dumps(s['by_type'], sort_keys=True)}",
        f"errors: {json.dumps(s['errors'], sort_keys=True) or '{}'}",
    ]
    sess = query(host, port, {"cmd": "SESSIONS"})["sessions"]
    for row in sess:
        lines.append(
            f"  [{row['session']}] node={row['node_id']} "
            f"state={row['state']} detached={row['detached']} "
            f"subs={row['subscriptions']} next_seq={row['next_seq']} "
            f"idle={row['idle_s']}s")
    return "\n".join(lines)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="lantern-monitor")
    ap.add_argument("--host", default=os.environ.get("LANTERN_HOST", "127.0.0.1"))
    ap.add_argument("--monitor-port", type=int, default=int(
        os.environ.get("LANTERN_MONITOR_PORT", DEFAULT_MONITOR_PORT)))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("stats")
    sub.add_parser("sessions")
    k = sub.add_parser("check")
    k.add_argument("--db", default=os.environ.get("LANTERN_DB", "lantern.db"))
    t = sub.add_parser("tail")
    t.add_argument("--n", type=int, default=20)
    w = sub.add_parser("watch")
    w.add_argument("--interval", type=float, default=2.0)
    args = ap.parse_args(argv)
    if args.cmd == "check":
        from .db import Database
        from .safety import run_checks
        db = Database(args.db)
        raised = run_checks(db)
        print(json.dumps({"raised": raised,
                          "open_flags": db.flags_list("open")}, indent=2))
    elif args.cmd == "stats":
        print(render_stats(args.host, args.monitor_port))
    elif args.cmd == "sessions":
        print(json.dumps(query(args.host, args.monitor_port,
                               {"cmd": "SESSIONS"}), indent=2))
    elif args.cmd == "tail":
        for ev in query(args.host, args.monitor_port,
                        {"cmd": "TAIL", "n": args.n})["events"]:
            print(json.dumps(ev, sort_keys=True))
    elif args.cmd == "watch":
        try:
            while True:
                print(render_stats(args.host, args.monitor_port), flush=True)
                print("---", flush=True)
                time.sleep(args.interval)
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

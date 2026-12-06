"""Lantern Protocol (LTP/1) — a stateful telemetry and control protocol.

Package layout:
  frames   — wire framing (newline-delimited JSON frames) + validation
  mce      — the Meridian Compensation Engine (proprietary component)
  server   — threaded TCP server + read-only monitor listener
  client   — client library + CLI
  monitor  — monitor CLI (talks to the server's monitor listener)
"""

__version__ = "1.0.0"
PROTOCOL = "LTP"
PROTOCOL_VERSION = 1
DEFAULT_PORT = 9773
DEFAULT_MONITOR_PORT = 9774
MAX_FRAME_BYTES = 65536

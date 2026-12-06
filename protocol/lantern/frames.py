"""Wire framing for LTP/1.

A frame is a single JSON object on one line (UTF-8, terminated by \\n).
Required header fields on every frame:

  v        protocol version (int, must be 1)
  type     message type (str)
  seq      per-session sequence number (int; 0 for pre-session frames)
  req_id   request identifier for idempotent retry (str or null)
  body     message payload (object)

Frames larger than MAX_FRAME_BYTES are rejected by the server with
error 1001 before parsing.
"""

from __future__ import annotations

import json

from . import MAX_FRAME_BYTES, PROTOCOL_VERSION

REQUIRED_FIELDS = ("v", "type", "seq", "req_id", "body")


class FrameError(ValueError):
    """Raised when a raw line cannot be decoded into a valid frame."""


def encode(frame: dict) -> bytes:
    line = json.dumps(frame, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(line) > MAX_FRAME_BYTES:
        raise FrameError(f"frame exceeds {MAX_FRAME_BYTES} bytes")
    return line + b"\n"


def make(msg_type: str, body: dict | None = None, *, seq: int = 0,
         req_id: str | None = None, version: int = PROTOCOL_VERSION) -> dict:
    return {"v": version, "type": msg_type, "seq": seq,
            "req_id": req_id, "body": body or {}}


def decode(line: bytes) -> dict:
    if len(line) > MAX_FRAME_BYTES:
        raise FrameError("oversized frame")
    try:
        frame = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FrameError(f"malformed frame: {exc}") from exc
    if not isinstance(frame, dict):
        raise FrameError("frame is not a JSON object")
    for field in REQUIRED_FIELDS:
        if field not in frame:
            raise FrameError(f"missing field: {field}")
    if not isinstance(frame["body"], dict):
        raise FrameError("body must be an object")
    return frame

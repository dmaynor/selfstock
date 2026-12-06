"""Per-message integrity for SECURED Lantern sessions (LTP/1 modes).

Stock constructions only (stdlib ``hmac`` / ``hashlib``, HMAC-SHA256):

* Session key, derived at AUTH success and held in memory only::

      session_key = HMAC-SHA256(secret,
          "lantern-session-key:{nonce}:{node_id}:{session}")

* Frame tag: every post-AUTH frame in a secured session carries a
  top-level ``mac`` field::

      mac = HMAC-SHA256(session_key,
          "{v}\\n{type}\\n{seq}\\n{req_id}\\n{canonical_body}")

  where ``canonical_body`` is the frame body re-serialised with
  ``json.dumps(sort_keys=True, separators=(",", ":"))`` and an absent
  ``req_id`` is rendered as the empty string. The ``mac`` field itself
  is not covered.

* Resume proof (secured sessions): the RESUME frame carries no
  ``mac``, but its body carries ``resume_mac``::

      resume_mac = HMAC-SHA256(session_key,
          "lantern-resume:{session}:{token}")

* Rekey on successful secured resume::

      new_key = HMAC-SHA256(old_key,
          "lantern-session-rekey:{session}:{new_token}")
"""

from __future__ import annotations

import hashlib
import hmac
import json


def canonical_body(body: dict) -> str:
    """Canonical re-serialisation of a frame body (spec form)."""
    return json.dumps(body, sort_keys=True, separators=(",", ":"))


def derive_session_key(secret: str, nonce: str, node_id: str,
                       session: str) -> bytes:
    """Derive the per-session key at AUTH success (raw 32 bytes)."""
    msg = f"lantern-session-key:{nonce}:{node_id}:{session}"
    return hmac.new(secret.encode("utf-8"), msg.encode("utf-8"),
                    hashlib.sha256).digest()


def compute_mac(session_key: bytes, frame: dict) -> str:
    """Compute the ``mac`` tag for a frame under ``session_key``."""
    req_id = frame.get("req_id")
    canonical = "{v}\n{type}\n{seq}\n{req_id}\n{body}".format(
        v=frame["v"], type=frame["type"], seq=frame["seq"],
        req_id=req_id if req_id is not None else "",
        body=canonical_body(frame["body"]))
    return hmac.new(session_key, canonical.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def tag_frame(frame: dict, session_key: bytes) -> dict:
    """Return a copy of ``frame`` with its ``mac`` field set."""
    tagged = dict(frame)
    tagged["mac"] = compute_mac(session_key, tagged)
    return tagged


def verify_frame(frame: dict, session_key: bytes | None) -> str:
    """Verify a frame's tag. Returns "verified" | "missing" | "invalid".

    Pure: no I/O, no mutation, no sequence/dedup state touched.
    """
    mac = frame.get("mac")
    if not isinstance(mac, str) or not mac:
        return "missing"
    if session_key is None:
        return "invalid"
    expected = compute_mac(session_key, frame)
    if hmac.compare_digest(mac, expected):
        return "verified"
    return "invalid"


def compute_resume_mac(session_key: bytes, session: str,
                       token: str) -> str:
    """Proof of session-key possession for a secured RESUME."""
    msg = f"lantern-resume:{session}:{token}"
    return hmac.new(session_key, msg.encode("utf-8"),
                    hashlib.sha256).hexdigest()


def verify_resume_mac(session_key: bytes | None, session: str,
                      token: str, presented) -> bool:
    if session_key is None or not isinstance(presented, str) \
            or not presented:
        return False
    expected = compute_resume_mac(session_key, session, token)
    return hmac.compare_digest(presented, expected)


def rekey(session_key: bytes, session: str, new_token: str) -> bytes:
    """Derive the replacement session key after a secured resume."""
    msg = f"lantern-session-rekey:{session}:{new_token}"
    return hmac.new(session_key, msg.encode("utf-8"),
                    hashlib.sha256).digest()

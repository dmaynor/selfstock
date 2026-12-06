"""Meridian Compensation Engine (MCE) — PROPRIETARY component.

The public documentation describes the MCE interface only: a raw
telemetry value (and the ambient temperature reported alongside it)
goes in, a compensated value comes out. The mapping itself is
proprietary and is intentionally not described in any documentation
in this repository. This module is the sole ground truth.

Behaviour summary for maintainers (not the mapping): the mapping is
deterministic, continuous, piecewise, and ambient-sensitive, so it can
be characterised experimentally by probing (raw, ambient) pairs and
observing compensated outputs.
"""

from __future__ import annotations


def compensate(raw: float, ambient: float = 20.0) -> float:
    """Return the compensated value for a raw reading."""
    if raw < 0.0:
        base = raw * 0.87
    elif raw <= 50.0:
        base = raw + 2.5
    elif raw <= 120.0:
        base = 52.5 + (raw - 50.0) * 0.93
    else:
        base = 117.6 + (raw - 120.0) * 0.78
    return round(base + (ambient - 20.0) * 0.11, 4)

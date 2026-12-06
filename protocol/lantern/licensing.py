"""Licensing integration (client side of the licensing service).

The server validates license keys against a licensing service
endpoint and receives the enabled feature set. Internal design
note — the service's own documentation lives with the service;
this module is only the integration seam.

Behaviour:
* No endpoint configured -> DEMO MODE: all features except
  `secure-mode` enabled (see DEMO_FEATURES).
* Endpoint configured but unreachable -> DEMO MODE (degraded),
  same demo feature set, and the fact is logged to the event ring.
* Key valid -> exactly the features the service returns.
* Key invalid / revoked / instance mismatch -> no gated features.
* No key presented (endpoint configured) -> base features only
  (publish, subscribe).

Validation results are cached for CACHE_TTL_S seconds, so feature
changes at the service take effect without a reconnect.
"""

from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
import urllib.request

# The licensing feature whose presence in a validated key's feature
# set selects SECURED session mode (modes plan, single source of
# truth for the feature name).
SECURE_FEATURE = "secure-mode"

ALL_FEATURES = {"publish", "subscribe", "config-write",
                "history-query", "telemetry", SECURE_FEATURE}
# Demo paths (no endpoint configured, or endpoint unreachable) never
# validated a key, so there is no key material to derive a session
# key from: the demo feature set excludes the secure feature and
# demo sessions run UNSECURED with a demo mode_source.
DEMO_FEATURES = ALL_FEATURES - {SECURE_FEATURE}
BASE_FEATURES = {"publish", "subscribe"}
CACHE_TTL_S = 2.0


def key_fingerprint(key: str | None) -> str | None:
    """Masked key identifier: first 12 hex of SHA-256 of the key.

    The raw key is never stored or displayed; this fingerprint is
    the only key-derived value recorded as mode evidence.
    """
    if not key:
        return None
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


class LicensingClient:
    def __init__(self, endpoint: str | None):
        self.endpoint = endpoint.rstrip("/") if endpoint else None
        self._cache: dict[str, tuple[float, set | None]] = {}
        self.degraded = False

    def _lookup(self, key: str, instance: str) -> set | None:
        """Validated feature set for a key, or None if the licensing
        service was unreachable. Shares the features_for() cache."""
        now = time.time()
        hit = self._cache.get(key)
        if hit and now - hit[0] < CACHE_TTL_S:
            return hit[1]
        feats = self._validate(key, instance)
        self._cache[key] = (now, feats)
        return feats

    def features_for(self, key: str | None, instance: str) -> set:
        if self.endpoint is None:
            return set(DEMO_FEATURES)
        if not key:
            return set(BASE_FEATURES)
        feats = self._lookup(key, instance)
        if feats is None:            # service unreachable -> degraded
            self.degraded = True
            return set(DEMO_FEATURES)
        return set(feats)

    def mode_for(self, key: str | None, instance: str):
        """Resolve the session mode for a key at AUTH time.

        Returns ``(mode, mode_source, features, secured_capable)``:

        * ``mode`` is ``"secured"`` or ``"unsecured"``;
        * ``mode_source`` is one of ``license``, ``no-key``,
          ``invalid-key``, ``demo-no-endpoint``, ``demo-degraded``;
        * ``features`` is the validated feature set (the demo set on
          demo paths, exactly as features_for() returns);
        * ``secured_capable`` is True/False when a real validation
          decided it, or None when capability is honestly unknown
          (demo / degraded paths — no key was validated).
        """
        if self.endpoint is None:
            return ("unsecured", "demo-no-endpoint",
                    set(DEMO_FEATURES), None)
        if not key:
            return ("unsecured", "no-key", set(BASE_FEATURES),
                    SECURE_FEATURE in BASE_FEATURES)
        feats = self._lookup(key, instance)
        if feats is None:            # service unreachable -> degraded
            self.degraded = True
            return ("unsecured", "demo-degraded",
                    set(DEMO_FEATURES), None)
        feats = set(feats)
        if not feats:
            # Invalid / revoked / instance-mismatched key: the
            # service returned no features (features_for semantics).
            return ("unsecured", "invalid-key", feats, False)
        capable = SECURE_FEATURE in feats
        return ("secured" if capable else "unsecured", "license",
                feats, capable)

    def _validate(self, key: str, instance: str) -> set | None:
        url = (f"{self.endpoint}/api/validate?"
               + urllib.parse.urlencode({"key": key,
                                         "instance": instance}))
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                body = json.loads(r.read())
        except (OSError, json.JSONDecodeError):
            return None
        if not body.get("valid"):
            return set()
        return set(body.get("features", []))

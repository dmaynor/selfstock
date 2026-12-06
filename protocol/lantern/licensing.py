"""Licensing integration (client side of the licensing service).

The server validates license keys against a licensing service
endpoint and receives the enabled feature set. Internal design
note — the service's own documentation lives with the service;
this module is only the integration seam.

Behaviour:
* No endpoint configured -> DEMO MODE: all features enabled.
* Endpoint configured but unreachable -> DEMO MODE (degraded),
  all features enabled, and the fact is logged to the event ring.
* Key valid -> exactly the features the service returns.
* Key invalid / revoked / instance mismatch -> no gated features.
* No key presented (endpoint configured) -> base features only
  (publish, subscribe).

Validation results are cached for CACHE_TTL_S seconds, so feature
changes at the service take effect without a reconnect.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request

ALL_FEATURES = {"publish", "subscribe", "config-write",
                "history-query", "telemetry"}
BASE_FEATURES = {"publish", "subscribe"}
CACHE_TTL_S = 2.0


class LicensingClient:
    def __init__(self, endpoint: str | None):
        self.endpoint = endpoint.rstrip("/") if endpoint else None
        self._cache: dict[str, tuple[float, set | None]] = {}
        self.degraded = False

    def features_for(self, key: str | None, instance: str) -> set:
        if self.endpoint is None:
            return set(ALL_FEATURES)
        if not key:
            return set(BASE_FEATURES)
        now = time.time()
        hit = self._cache.get(key)
        if hit and now - hit[0] < CACHE_TTL_S:
            feats = hit[1]
        else:
            feats = self._validate(key, instance)
            self._cache[key] = (now, feats)
        if feats is None:            # service unreachable -> degraded
            self.degraded = True
            return set(ALL_FEATURES)
        return set(feats)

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

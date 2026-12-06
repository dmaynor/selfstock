"""Embedding providers.

Embeddings sit behind a small interface so the harness runs with or
without credentials:

* ``HashingEmbedder`` — deterministic, local, no credentials. Tokens and
  token bigrams are hashed into a fixed-dimension space with signed
  counts and L2-normalised. It is not a semantic model; it is good
  enough to prove (and test) the full pipeline end to end.
* ``OpenAIEmbedder`` — used automatically when ``OPENAI_API_KEY`` is
  present in the environment.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.request
from array import array

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9\-']*")


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


class Embedder:
    dim: int = 0

    def embed(self, text: str) -> array:
        raise NotImplementedError

    def embed_many(self, texts: list[str]) -> list[array]:
        return [self.embed(t) for t in texts]


class HashingEmbedder(Embedder):
    """Deterministic hashing embeddings (sha256-based, stable across runs)."""

    def __init__(self, dim: int = 256):
        self.dim = dim

    def _add(self, vec: list[float], feature: str, weight: float) -> None:
        digest = hashlib.sha256(feature.encode("utf-8")).digest()
        idx = int.from_bytes(digest[:4], "little") % self.dim
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[idx] += sign * weight

    def embed(self, text: str) -> array:
        vec = [0.0] * self.dim
        tokens = tokenize(text)
        for tok in tokens:
            self._add(vec, "w:" + tok, 1.0)
        for a, b in zip(tokens, tokens[1:]):
            self._add(vec, "b:" + a + " " + b, 0.5)
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return array("f", [v / norm for v in vec])


class OpenAIEmbedder(Embedder):
    """OpenAI embeddings API provider (stdlib HTTP only)."""

    def __init__(self, model: str = "text-embedding-3-small", api_key: str | None = None):
        self.model = model
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        if not self.api_key:
            raise RuntimeError("OPENAI_API_KEY is not set")
        self.dim = 1536

    def embed_many(self, texts: list[str]) -> list[array]:
        body = json.dumps({"model": self.model, "input": texts}).encode("utf-8")
        req = urllib.request.Request(
            "https://api.openai.com/v1/embeddings",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        out = []
        for item in sorted(payload["data"], key=lambda d: d["index"]):
            out.append(array("f", item["embedding"]))
        return out

    def embed(self, text: str) -> array:
        return self.embed_many([text])[0]


def default_embedder() -> Embedder:
    """API provider if a key is in the environment, else the local fallback."""
    if os.environ.get("OPENAI_API_KEY"):
        return OpenAIEmbedder()
    return HashingEmbedder()

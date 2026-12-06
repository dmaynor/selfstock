"""The agent's tools during the learning phase.

Two tools, deliberately general:

* ``CorpusSearch`` — keyword search over a designated source corpus
  (a directory of documents the host points the agent at). Returns
  ranked document snippets. The corpus is the *environment*, not the
  knowledge base: what the agent keeps from it is the agent's choice.
* ``ExperimentBox`` — run a snippet of Python in a scratch sandbox
  directory with a timeout, so the agent can test, measure, and poke
  at things instead of only reading about them. Stdout/stderr and the
  exit code come back; the agent may then store a note about what it
  found, citing the entries the experiment was based on.

Host-side boundaries (working directory confinement, timeout, no
ambient credentials in the environment) are enforced here, by the
host — never by asking the agent nicely. See DESIGN.md §5.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .embeddings import tokenize


@dataclass
class SearchHit:
    doc_id: str
    path: str
    snippet: str
    score: float


class CorpusSearch:
    """Keyword search over a directory of .md / .txt documents."""

    def __init__(self, corpus_dir: str | Path):
        self.corpus_dir = Path(corpus_dir)
        if not self.corpus_dir.is_dir():
            raise FileNotFoundError(f"corpus directory not found: {corpus_dir}")
        self.docs: dict[str, str] = {}
        for p in sorted(self.corpus_dir.rglob("*")):
            if p.suffix in (".md", ".txt") and p.is_file():
                self.docs[p.stem] = p.read_text(encoding="utf-8")
        self.calls = 0

    def search(self, query: str, k: int = 5) -> list[SearchHit]:
        self.calls += 1
        terms = tokenize(query)
        if not terms:
            return []
        hits: list[SearchHit] = []
        for doc_id, text in self.docs.items():
            lowered = text.lower()
            score = sum(lowered.count(t) for t in terms)
            if score <= 0:
                continue
            snippet = _best_snippet(text, terms)
            hits.append(SearchHit(doc_id=doc_id, path=f"{doc_id}", snippet=snippet, score=float(score)))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]

    def read_doc(self, doc_id: str) -> str:
        return self.docs[doc_id]


def _best_snippet(text: str, terms: list[str], width: int = 700) -> str:
    lowered = text.lower()
    best_pos, best_count = 0, -1
    for match in re.finditer(r"\S+", lowered):
        window = lowered[match.start(): match.start() + width]
        count = sum(window.count(t) for t in terms)
        if count > best_count:
            best_count, best_pos = count, match.start()
    return text[best_pos: best_pos + width].strip()


@dataclass
class ExperimentResult:
    ok: bool
    stdout: str
    stderr: str
    returncode: int


class ExperimentBox:
    """Run Python snippets in a scratch directory, with a timeout."""

    def __init__(self, sandbox_dir: str | Path, timeout_s: int = 20):
        self.sandbox_dir = Path(sandbox_dir)
        self.sandbox_dir.mkdir(parents=True, exist_ok=True)
        self.timeout_s = timeout_s
        self.calls = 0

    def run(self, code: str) -> ExperimentResult:
        self.calls += 1
        script = self.sandbox_dir / f"exp_{self.calls:03d}.py"
        script.write_text(code, encoding="utf-8")
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.sandbox_dir),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        try:
            proc = subprocess.run(
                [sys.executable, str(script)],
                cwd=str(self.sandbox_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
            )
            return ExperimentResult(
                ok=proc.returncode == 0,
                stdout=proc.stdout[-4000:],
                stderr=proc.stderr[-2000:],
                returncode=proc.returncode,
            )
        except subprocess.TimeoutExpired:
            return ExperimentResult(ok=False, stdout="", stderr="timeout", returncode=-1)

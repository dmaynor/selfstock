"""The learning phase.

Before it is tasked, the agent gets a dedicated learning phase: the
seed-terms page, the search and experiment tools, its own empty
knowledge base, a budget, and a meter. What it stores — and what it
skips — is its decision. The host enforces the budget; the host does
not prescribe the strategy.

Every stored entry is logged with provenance (see store.py), so the
finished knowledge base is auditable entry by entry.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from .embeddings import Embedder
from .meter import Meter, approx_tokens
from .store import KnowledgeBase, chunk_text
from .tools import CorpusSearch, ExperimentBox, SearchHit


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class Budget:
    max_search_calls: int = 60
    max_experiment_calls: int = 40
    max_entries: int = 500
    max_seconds: float = 600.0


class LearningContext:
    """The tool facade the agent sees during learning. Host-enforced budget."""

    def __init__(
        self,
        kb: KnowledgeBase,
        corpus: CorpusSearch,
        box: ExperimentBox,
        budget: Budget,
        simulator_path: str | Path | None = None,
    ):
        self.kb = kb
        self.corpus = corpus
        self.box = box
        self.budget = budget
        self.simulator_path = str(simulator_path) if simulator_path else None
        self.meter = Meter()
        self._start = time.time()
        self._stored_chunk_keys: set[str] = set()

    # -- budget ----------------------------------------------------------
    def _check(self, kind: str) -> None:
        if time.time() - self._start > self.budget.max_seconds:
            raise BudgetExceeded("learning budget exhausted: time")
        if kind == "search" and self.meter.search_calls >= self.budget.max_search_calls:
            raise BudgetExceeded("learning budget exhausted: search calls")
        if kind == "experiment" and self.meter.experiment_calls >= self.budget.max_experiment_calls:
            raise BudgetExceeded("learning budget exhausted: experiment calls")
        if kind == "store" and self.meter.entries_stored >= self.budget.max_entries:
            raise BudgetExceeded("learning budget exhausted: entries")

    # -- tools -----------------------------------------------------------
    def search(self, query: str, k: int = 5) -> list[SearchHit]:
        self._check("search")
        self.meter.search_calls += 1
        self.meter.prompt_tokens += approx_tokens(query)
        return self.corpus.search(query, k=k)

    def read_doc(self, doc_id: str) -> str:
        return self.corpus.read_doc(doc_id)

    def store_source(self, text: str, *, source: str, query: str) -> list[int]:
        """Chunk and store source material. Duplicates are skipped."""
        ids: list[int] = []
        for chunk in chunk_text(text):
            key = f"{source}:{chunk[:120]}"
            if key in self._stored_chunk_keys:
                continue
            self._check("store")
            entry_id = self.kb.add(chunk, kind="source", source=source, query=query)
            self._stored_chunk_keys.add(key)
            self.meter.entries_stored += 1
            ids.append(entry_id)
        return ids

    def experiment(self, code: str):
        """Run an experiment in the sandbox. Raw code in, observation out."""
        self._check("experiment")
        self.meter.experiment_calls += 1
        return self.box.run(code)

    def store_experiment(self, text: str, *, run: str, surface: str = "simulator") -> int:
        """Store raw experiment evidence: what was run, what was observed."""
        self._check("store")
        entry_id = self.kb.add(text, kind="experiment", source=surface, run=run)
        self.meter.entries_stored += 1
        return entry_id

    def store_conclusion(self, text: str, *, derived_from: list[int],
                         source: str = "agent-conclusion") -> int:
        """Store a conclusion. The store rejects it if it cites no evidence."""
        self._check("store")
        entry_id = self.kb.add(text, kind="conclusion", source=source,
                               derived_from=derived_from)
        self.meter.entries_stored += 1
        return entry_id


def run_learning(driver, seed_terms: list[str], ctx: LearningContext) -> dict:
    """Run one agent's learning phase and return the meter summary."""
    driver.learn(seed_terms, ctx)
    summary = ctx.meter.summary()
    summary["kb_entries"] = ctx.kb.count()
    return summary


def make_learning_context(
    agent_dir: str | Path,
    corpus_dir: str | Path,
    embedder: Embedder,
    budget: Budget | None = None,
    simulator_path: str | Path | None = None,
) -> LearningContext:
    agent_dir = Path(agent_dir)
    kb = KnowledgeBase(agent_dir / "kb.sqlite", embedder)
    corpus = CorpusSearch(corpus_dir)
    box = ExperimentBox(agent_dir / "sandbox")
    return LearningContext(kb=kb, corpus=corpus, box=box, budget=budget or Budget(),
                           simulator_path=simulator_path)

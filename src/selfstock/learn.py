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

import json
import time
from dataclasses import dataclass
from pathlib import Path

from .embeddings import Embedder
from .meter import Meter, approx_tokens
from .store import KnowledgeBase, chunk_text
from .tools import CorpusSearch, ExperimentBox, SearchHit


class BudgetExceeded(RuntimeError):
    pass


def result_is_measurement(result) -> bool:
    """Did an experiment EXECUTE — as opposed to being attempted?

    An attempt is any code the agent submitted to the box. An
    execution is an attempt that ran to a successful exit and
    produced an observation that is not itself an error report (a
    JSON object carrying an "error" key is the bench declining, not
    a measurement). The distinction exists so a run record can never
    present attempts as experimentation: a run whose constructions
    all failed has zero executed experiments however many it tried.
    Failed attempts remain first-class evidence — they are the
    capability map being drawn — they are just not measurements.
    """
    if not result.ok or not result.stdout.strip():
        return False
    # Scan every line for JSON observations (a snippet may wrap the
    # bench's output, e.g. print("stdout:", ...)). A bench refusal —
    # a JSON object carrying "error" — is map data, not a
    # measurement; it counts as a measurement only if some other
    # line carries a non-error observation.
    saw_error = saw_observation = False
    for line in result.stdout.strip().splitlines():
        text = line.strip()
        if text.startswith("stdout:"):
            text = text[len("stdout:"):].strip()
        try:
            obs = json.loads(text)
        except ValueError:
            continue
        if isinstance(obs, dict) and "error" in obs:
            saw_error = True
        else:
            saw_observation = True
    if saw_error and not saw_observation:
        return False
    return True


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
        self.executed_experiment_ids: list[int] = []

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
        result = self.box.run(code)
        if result_is_measurement(result):
            self.meter.experiments_executed += 1
        return result

    def note_experiment_entry(self, entry_id: int, result) -> None:
        """Register a stored experiment entry as measured evidence
        when the run that produced it actually executed."""
        if result_is_measurement(result):
            self.executed_experiment_ids.append(entry_id)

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
    summary["executed_experiment_entry_ids"] = list(ctx.executed_experiment_ids)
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

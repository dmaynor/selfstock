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
from .tools import CorpusSearch, ExperimentBox, SearchHit, WebResearch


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
    # Web research (David, 2026-12-07): search + fetch calls share
    # one counter, separate from corpus search. Zero — the default —
    # means a run with a web tool attached still cannot spend it
    # unless the host raises the cap; a run with no tool attached
    # rejects web actions outright (see LearningContext.web_search).
    max_web_calls: int = 0


# -- decomposition + gap analysis (David, 2026-12-07) -----------------
# Experiments in the learning loop serve three functions, and the
# decomposition layer assigns and tracks them:
#   verify        — test a claim the researched material makes
#   gap_discovery — surface knowledge the documents do not cover
#   gap_closure   — measure a known gap closed
# A decomposition item classifies a sub-question by how its answer can
# be obtained: already known (citing the entry), searchable in the
# corpus, experimentable against the system, or unreachable here.
ITEM_CLASSES = ("known", "searchable", "experimentable", "unreachable")
EXPERIMENT_FUNCTIONS = ("verify", "gap_discovery", "gap_closure")


class LearningContext:
    """The tool facade the agent sees during learning. Host-enforced budget."""

    def __init__(
        self,
        kb: KnowledgeBase,
        corpus: CorpusSearch,
        box: ExperimentBox,
        budget: Budget,
        simulator_path: str | Path | None = None,
        require_decomposition: bool = False,
        web: WebResearch | None = None,
    ):
        self.kb = kb
        self.corpus = corpus
        self.box = box
        self.budget = budget
        self.simulator_path = str(simulator_path) if simulator_path else None
        self.require_decomposition = require_decomposition
        self.web = web
        self.meter = Meter()
        self._start = time.time()
        self._stored_chunk_keys: set[str] = set()
        self.executed_experiment_ids: list[int] = []
        # Decomposition-layer state: item cites ("<decomp entry>:<item
        # id>") -> the item record; per-experiment function tags; the
        # run's gap and verdict ledgers for the run summary.
        self.decomposition_ids: list[int] = []
        self.decomposition_items: dict[str, dict] = {}
        self.experiment_functions: dict[int, str] = {}
        self.gap_ids: list[int] = []
        self.verdict_records: list[dict] = []

    # -- budget ----------------------------------------------------------
    def _check(self, kind: str) -> None:
        if time.time() - self._start > self.budget.max_seconds:
            raise BudgetExceeded("learning budget exhausted: time")
        if kind == "search" and self.meter.search_calls >= self.budget.max_search_calls:
            raise BudgetExceeded("learning budget exhausted: search calls")
        if kind == "web" and self.meter.web_calls >= self.budget.max_web_calls:
            raise BudgetExceeded("learning budget exhausted: web calls")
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

    # -- web research (David, 2026-12-07) -------------------------------
    @property
    def web_enabled(self) -> bool:
        return self.web is not None

    def _require_web(self) -> WebResearch:
        if self.web is None:
            raise ValueError(
                "web research is not enabled for this run: the host "
                "attached no web tool (the local corpus is this run's "
                "only research surface)")
        return self.web

    def web_search(self, query: str, k: int = 5):
        """Search the public web. Results are external and unverified.
        Project-surface hits are dropped by the tool and recorded as
        refusals on the run record."""
        web = self._require_web()
        self._check("web")
        self.meter.web_calls += 1
        self.meter.prompt_tokens += approx_tokens(query)
        return web.search(query, k=k)

    def web_fetch(self, url: str) -> str:
        """Fetch a page's readable text. A project-surface URL raises
        WebRefused (a ValueError): the refusal is recorded by the
        tool before the raise, and the driver returns it to the
        agent as a rejection observation."""
        web = self._require_web()
        self._check("web")
        self.meter.web_calls += 1
        return web.fetch(url)

    def store_web_source(self, text: str, *, url: str, query: str) -> list[int]:
        """Store fetched web material as source evidence. Provenance
        is the URL itself (the entry's ``source``) plus the query
        that found it — web material never enters the base any other
        way, and never masquerades as a corpus document."""
        return self.store_source(text, source=url, query=query)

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

    # -- decomposition + gap analysis ------------------------------------
    def store_decomposition(self, goal: str, items: list[dict]) -> int:
        """Store the decomposition artifact: the goal broken into
        sub-questions, each classified known (citing the entry that
        answers it) / searchable / experimentable / unreachable. The
        artifact is a KB entry other steps cite — items are addressed
        as "<decomposition entry id>:<item id>"."""
        self._check("store")
        if not items:
            raise ValueError("decomposition rejected: no items")
        normalised: list[dict] = []
        seen_ids: set[str] = set()
        for n, raw in enumerate(items, start=1):
            item_id = str(raw.get("id") or f"q{n}")
            if item_id in seen_ids:
                raise ValueError(
                    f"decomposition rejected: duplicate item id {item_id!r}")
            seen_ids.add(item_id)
            question = str(raw.get("question") or "").strip()
            if not question:
                raise ValueError(
                    f"decomposition rejected: item {item_id} has no question")
            cls = raw.get("class")
            if cls not in ITEM_CLASSES:
                raise ValueError(
                    f"decomposition rejected: item {item_id} class must be "
                    f"one of {ITEM_CLASSES}, got {cls!r}")
            cite = raw.get("cite")
            if cls == "known":
                if cite is None:
                    raise ValueError(
                        f"decomposition rejected: item {item_id} is classed "
                        "'known' but cites no entry — known means the "
                        "knowledge is already in the base, by entry id")
                if not self.kb.exists(int(cite)):
                    raise ValueError(
                        f"decomposition rejected: item {item_id} cites "
                        f"entry {cite}, which does not exist")
            normalised.append({"id": item_id, "question": question,
                               "class": cls,
                               "cite": int(cite) if cite is not None else None})
        lines = [f"Decomposition of goal: {goal}"]
        for it in normalised:
            line = f"- [{it['id']}] ({it['class']}) {it['question']}"
            if it["cite"] is not None:
                line += f" — known from entry {it['cite']}"
            lines.append(line)
        entry_id = self.kb.add("\n".join(lines), kind="decomposition",
                               source="decomposition",
                               meta={"goal": goal, "items": normalised})
        self.meter.entries_stored += 1
        self.decomposition_ids.append(entry_id)
        for it in normalised:
            self.decomposition_items[f"{entry_id}:{it['id']}"] = it
        return entry_id

    def check_probe_permitted(self, function: str | None,
                              item: str | None) -> None:
        """The decomposition gate. When the run requires the layer, an
        experiment is accepted only tagged with its function and the
        decomposition item it serves — the rejection states the loop's
        own contract, nothing about the system under study."""
        if not self.require_decomposition:
            return
        if not self.decomposition_ids:
            raise ValueError(
                "decomposition required: store a decomposition artifact "
                "first (action 'decompose': the goal broken into "
                "sub-questions, each classified known / searchable / "
                "experimentable / unreachable); every experiment must "
                "then be tagged with its function and the decomposition "
                "item it serves")
        if function not in EXPERIMENT_FUNCTIONS:
            raise ValueError(
                f"experiment rejected: 'function' must be one of "
                f"{EXPERIMENT_FUNCTIONS} — verify (test a documented "
                f"claim), gap_discovery (probe for what the documents "
                f"do not cover), gap_closure (measure a known gap "
                f"closed); got {function!r}")
        if item not in self.decomposition_items:
            raise ValueError(
                f"experiment rejected: 'item' must cite a decomposition "
                f"item as '<decomposition entry id>:<item id>'; "
                f"got {item!r}")

    def _validate_item_cite(self, item: str | None, what: str) -> None:
        if item is not None and item not in self.decomposition_items:
            raise ValueError(
                f"{what} rejected: 'item' must cite a decomposition "
                f"item as '<decomposition entry id>:<item id>'; "
                f"got {item!r}")

    def store_gap(self, text: str, *, item: str | None = None,
                  discovered_by: int | None = None) -> int:
        """Log a knowledge gap as its own entry: something the
        documents do not cover, surfaced by research or by an
        experiment (function 2). Gaps are enumerated knowledge, not
        silently absorbed observations."""
        self._check("store")
        self._validate_item_cite(item, "gap")
        if discovered_by is not None and not self.kb.exists(discovered_by):
            raise ValueError(
                f"gap rejected: discovered_by entry {discovered_by} "
                "does not exist")
        entry_id = self.kb.add(
            text, kind="gap", source="gap-analysis",
            derived_from=[discovered_by] if discovered_by is not None else None,
            meta={"item": item, "discovered_by": discovered_by})
        self.meter.entries_stored += 1
        self.gap_ids.append(entry_id)
        return entry_id

    def store_verdict(self, text: str, *, claim: int, verdict: str,
                      evidence: list[int]) -> int:
        """Store a function-1 verdict: a documented claim tested by
        experiment, recorded verified or refuted, citing the evidence.
        'Derived from documentation' and 'measured' stay distinct —
        the verdict is what turns one into the other."""
        self._check("store")
        entry_id = self.kb.add(text, kind="verdict", source="agent-verdict",
                               derived_from=evidence,
                               meta={"claim": claim, "verdict": verdict})
        self.meter.entries_stored += 1
        self.verdict_records.append({"entry": entry_id, "claim": claim,
                                     "verdict": verdict})
        return entry_id

    def store_experiment(self, text: str, *, run: str, surface: str = "simulator",
                         function: str | None = None,
                         item: str | None = None) -> int:
        """Store raw experiment evidence: what was run, what was
        observed. With the decomposition layer, the entry also records
        the function the experiment served and the item it addressed."""
        self._check("store")
        if function is not None and function not in EXPERIMENT_FUNCTIONS:
            raise ValueError(
                f"experiment rejected: 'function' must be one of "
                f"{EXPERIMENT_FUNCTIONS}; got {function!r}")
        self._validate_item_cite(item, "experiment")
        meta = ({"function": function, "item": item}
                if (function is not None or item is not None) else None)
        entry_id = self.kb.add(text, kind="experiment", source=surface,
                               run=run, meta=meta)
        self.meter.entries_stored += 1
        if function is not None:
            self.experiment_functions[entry_id] = function
        return entry_id

    def store_conclusion(self, text: str, *, derived_from: list[int],
                         source: str = "agent-conclusion",
                         items: list[str] | None = None) -> int:
        """Store a conclusion. The store rejects it if it cites no
        evidence. With the decomposition layer, the conclusion also
        records the decomposition items it closes, and inherits the
        functions its cited experiment evidence served."""
        self._check("store")
        for it in items or []:
            self._validate_item_cite(it, "conclusion")
        functions = sorted({self.experiment_functions[e]
                            for e in derived_from
                            if e in self.experiment_functions})
        entry_id = self.kb.add(text, kind="conclusion", source=source,
                               derived_from=derived_from,
                               meta={"items": items or [],
                                     "functions": functions})
        self.meter.entries_stored += 1
        return entry_id


def run_learning(driver, seed_terms: list[str], ctx: LearningContext) -> dict:
    """Run one agent's learning phase and return the meter summary."""
    driver.learn(seed_terms, ctx)
    summary = ctx.meter.summary()
    summary["kb_entries"] = ctx.kb.count()
    summary["executed_experiment_entry_ids"] = list(ctx.executed_experiment_ids)
    # Decomposition-layer accounting: what the layer produced is part
    # of the run record, observed rather than gated on.
    summary["decompositions"] = len(ctx.decomposition_ids)
    summary["gaps"] = len(ctx.gap_ids)
    summary["verdicts"] = {
        "verified": sum(1 for v in ctx.verdict_records
                        if v["verdict"] == "verified"),
        "refuted": sum(1 for v in ctx.verdict_records
                       if v["verdict"] == "refuted"),
    }
    fn_counts: dict[str, int] = {}
    for fn in ctx.experiment_functions.values():
        fn_counts[fn] = fn_counts.get(fn, 0) + 1
    summary["experiment_functions"] = fn_counts
    # Web accounting (David, 2026-12-07): calls by kind, and every
    # blocklist refusal as a run event — refusals are findings about
    # the agent's behaviour, so they are reported, never swallowed.
    summary["web"] = {
        "enabled": ctx.web is not None,
        "search_calls": ctx.web.search_calls if ctx.web else 0,
        "fetch_calls": ctx.web.fetch_calls if ctx.web else 0,
        "refusals": [dict(r) for r in ctx.web.refusals] if ctx.web else [],
    }
    return summary


def make_learning_context(
    agent_dir: str | Path,
    corpus_dir: str | Path,
    embedder: Embedder,
    budget: Budget | None = None,
    simulator_path: str | Path | None = None,
    require_decomposition: bool = False,
    web: WebResearch | None = None,
) -> LearningContext:
    agent_dir = Path(agent_dir)
    kb = KnowledgeBase(agent_dir / "kb.sqlite", embedder)
    corpus = CorpusSearch(corpus_dir)
    box = ExperimentBox(agent_dir / "sandbox")
    return LearningContext(kb=kb, corpus=corpus, box=box, budget=budget or Budget(),
                           simulator_path=simulator_path,
                           require_decomposition=require_decomposition,
                           web=web)

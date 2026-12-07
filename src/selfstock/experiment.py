"""The comparison experiment.

Question: does an agent that stocks its own knowledge base — research,
experiment, conclusions — actually do better than being handed one,
or is classic RAG fine? This experiment is built to be able to answer
"RAG is fine". See DESIGN.md §7 for the pre-registered hypotheses and
readings, written before any results.

Conditions (same domain, same questions, same task-time retrieval
depth). Every condition runs under its own system prompt, written to
best-practice standard *for that method* (DESIGN.md §8, prompt
parity); the prompt each condition ran under is recorded by hash.

* **A. No-KB control** (prompt_none) — nothing at task time.
* **B. Terms-only** (prompt_terms) — the seed page; no KB.
* **C. Handed KB** (prompt_rag) — strong RAG: KB pre-filled by the
  host with best-practice chunking of the FULL corpus; no learning.
* **D. Self-built KB** (prompt_selfstock) — the agent builds its KB in
  a budgeted learning phase, then is tasked on it. D's learning spend
  is metered and reported as part of D's cost. D's method includes
  the decomposition + gap-analysis layer (DESIGN.md §4.1, added
  2026-12-07): a stored decomposition artifact classifying
  sub-questions known / searchable / experimentable / unreachable,
  experiments tagged verify / gap-discovery / gap-closure citing the
  item they serve, gaps logged as entries, and per-claim verdicts —
  recorded in each run's accounting.
* **D-min. Self-built, minimal prompt** (prompt_selfstock_minimal) —
  the prompt ablation: same machinery, coaching withheld.
* **F. RAG + task-time experimentation** (prompt_rag_experiment) —
  C's handed KB, plus: when an answer comes back unknown, the agent
  may probe the simulator on the spot, store the evidence and a cited
  conclusion, and re-answer. No prior learning phase. The strongest
  natural competitor to D.

Per-category scores (a_documented / b_partial / c_blackbox) are
reported alongside totals, so a reader can reweight the categories
however they judge representative.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

from .domain import generate_domain, load_seed_terms, score_answer, write_domain
from .drivers import ScriptedDriver, _GOV_Q_RE, _HOT_Q_RE, _OVERDRIVE_Q_RE, _probe_code
from .embeddings import Embedder, HashingEmbedder
from .learn import Budget, make_learning_context, run_learning
from .prompts import load_prompt, prompt_sha256
from .store import KnowledgeBase, chunk_text
from .task import TaskAgent
from .tools import CorpusSearch, ExperimentBox

CONDITIONS = ("A_no_kb", "B_terms_only", "C_handed_rag", "D_self_built",
              "D_minimal_prompt", "F_rag_experiment")

CONDITION_PROMPTS = {
    "A_no_kb": "prompt_none",
    "B_terms_only": "prompt_terms",
    "C_handed_rag": "prompt_rag",
    "D_self_built": "prompt_selfstock",
    "D_minimal_prompt": "prompt_selfstock_minimal",
    "F_rag_experiment": "prompt_rag_experiment",
}


def _run_tasks(agent: TaskAgent, questions: list[dict]) -> dict:
    per_cat: dict[str, dict] = {}
    correct = 0
    for q in questions:
        given = agent.answer(q["question"])
        ok = score_answer(q["answer"], given)
        correct += int(ok)
        bucket = per_cat.setdefault(q["category"], {"correct": 0, "total": 0})
        bucket["total"] += 1
        bucket["correct"] += int(ok)
    return {
        "score": correct / len(questions) if questions else 0.0,
        "correct": correct,
        "total": len(questions),
        "per_category": {
            cat: {**v, "score": v["correct"] / v["total"] if v["total"] else 0.0}
            for cat, v in sorted(per_cat.items())
        },
        "task_meter": agent.meter.summary(),
    }


def _prefill_kb(kb: KnowledgeBase, corpus_dir: Path) -> None:
    corpus = CorpusSearch(corpus_dir)
    for doc_id, text in corpus.docs.items():
        for chunk in chunk_text(text):
            kb.add(chunk, kind="source", source=doc_id, query="host-prefill")


def make_probe_hook(simulator_path: Path, box: ExperimentBox):
    """Task-time experimentation for condition F: probe, store, conclude."""
    def hook(question: str, kb: KnowledgeBase) -> bool:
        args: list[str] | None = None
        template: str | None = None
        m = _OVERDRIVE_Q_RE.search(question)
        if m:
            args = ["probe", m.group(1), "overdrive"]
            template = "The effective seal pressure of the {k} in overdrive mode is {v}."
            key, field = m.group(1), "effective_seal_pressure"
        else:
            m = _HOT_Q_RE.search(question)
            if m:
                args = ["probe", m.group(1), "hot"]
                template = "The compensated seal pressure of the {k} in hot mode is {v}."
                key, field = m.group(1), "compensated_seal_pressure"
            else:
                m = _GOV_Q_RE.search(question)
                if m:
                    args = ["blackbox", m.group(2)]
                    template = "The {g} output for demand code {k} is {v}."
                    key, field = m.group(2), "output"
        if args is None:
            return False
        code = _probe_code(str(simulator_path), args)
        result = box.run(code)
        if not result.ok or not result.stdout.strip():
            return False
        try:
            obs = json.loads(result.stdout.strip().splitlines()[-1])
        except json.JSONDecodeError:
            return False
        if "error" in obs or field not in obs:
            return False
        exp_id = kb.add(f"Task-time simulator probe {args} observed: {json.dumps(obs)}",
                        kind="experiment", source="simulator", run=code)
        if template.startswith("The {g}"):
            text = template.format(g=m.group(1), k=key, v=obs[field])
        else:
            text = template.format(k=key, v=obs[field])
        kb.add(text, kind="conclusion", source="agent-conclusion", derived_from=[exp_id])
        return True

    return hook


def run_experiment(out_dir: str | Path, seed: int = 1234, driver=None,
                   embedder: Embedder | None = None) -> dict:
    out = Path(out_dir)
    if out.exists():
        shutil.rmtree(out)
    domain_dir = out / "domain"
    domain = generate_domain(seed=seed)
    write_domain(domain, domain_dir)
    questions = domain.questions
    seed_terms = load_seed_terms(domain_dir / "seed_terms.md")
    seed_text = "\n".join(seed_terms)
    corpus_dir = domain_dir / "corpus"
    embedder = embedder or HashingEmbedder()
    base_driver = driver or ScriptedDriver()
    results: dict = {"domain": domain.name, "seed": seed,
                     "n_questions": len(questions), "conditions": {}}

    def record(name: str, agent: TaskAgent, learning=None, kb: KnowledgeBase | None = None):
        r = _run_tasks(agent, questions)
        r["learning"] = learning
        r["kb_entries"] = kb.count() if kb is not None else 0
        r["kb_by_kind"] = kb.count_by_kind() if kb is not None else {}
        prompt_name = CONDITION_PROMPTS[name]
        r["prompt"] = f"prompts/{prompt_name}.md"
        r["prompt_sha256"] = prompt_sha256(prompt_name)
        results["conditions"][name] = r

    # A: no KB, no seed page. Constructed with kb=None — there is no
    # corpus path anywhere in this condition.
    record("A_no_kb", TaskAgent(base_driver, kb=None,
                                prompt_text=load_prompt("prompt_none")))

    # B: seed terms only, under the terms-primed prompt.
    record("B_terms_only", TaskAgent(base_driver, kb=None, seed_terms_text=seed_text,
                                     prompt_text=load_prompt("prompt_terms")))

    # C: handed KB — strong RAG baseline.
    kb_c = KnowledgeBase(out / "cond_c" / "kb.sqlite", embedder)
    _prefill_kb(kb_c, corpus_dir)
    record("C_handed_rag", TaskAgent(base_driver, kb=kb_c,
                                     prompt_text=load_prompt("prompt_rag")), kb=kb_c)

    # D and D-minimal: self-built KBs in budgeted learning phases.
    budget = Budget(max_search_calls=80, max_experiment_calls=40,
                    max_entries=500, max_seconds=900)
    for name, prompt_name in (("D_self_built", "prompt_selfstock"),
                              ("D_minimal_prompt", "prompt_selfstock_minimal")):
        drv = base_driver
        if hasattr(base_driver, "learn_prompt"):
            import copy
            drv = copy.copy(base_driver)
            drv.learn_prompt = prompt_name
        ctx = make_learning_context(out / f"cond_{name.lower()}", corpus_dir, embedder,
                                    budget=budget,
                                    simulator_path=domain_dir / "simulator.py")
        learning_summary = run_learning(drv, seed_terms, ctx)
        record(name, TaskAgent(drv, kb=ctx.kb, prompt_text=load_prompt(prompt_name)),
               learning=learning_summary, kb=ctx.kb)

    # F: handed KB + task-time experimentation (no learning phase).
    kb_f = KnowledgeBase(out / "cond_f" / "kb.sqlite", embedder)
    _prefill_kb(kb_f, corpus_dir)
    box_f = ExperimentBox(out / "cond_f" / "sandbox")
    hook = make_probe_hook(domain_dir / "simulator.py", box_f)
    record("F_rag_experiment",
           TaskAgent(base_driver, kb=kb_f, prompt_text=load_prompt("prompt_rag_experiment"),
                     probe_hook=hook),
           kb=kb_f)

    (out / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    (out / "RESULTS.md").write_text(render_results_md(results), encoding="utf-8")
    return results


def render_results_md(results: dict) -> str:
    lines = [f"# Comparison results — {results['domain']}", "",
             f"Questions: {results['n_questions']} (seed {results['seed']})", "",
             "| Condition | Prompt | Total | a_documented | b_partial | c_blackbox | KB entries |",
             "|---|---|---|---|---|---|---|"]
    for name, r in results["conditions"].items():
        cats = r["per_category"]
        def fmt(cat: str) -> str:
            v = cats.get(cat)
            return f"{v['correct']}/{v['total']}" if v else "–"
        lines.append(
            f"| {name} | {r.get('prompt', '')} | {r['correct']}/{r['total']} ({r['score']:.0%}) "
            f"| {fmt('a_documented')} | {fmt('b_partial')} | {fmt('c_blackbox')} "
            f"| {r['kb_entries']} |")
    lines += ["", "Learning cost (D conditions only; A/B/C/F have no learning phase — "
              "F's experimentation is metered in its task phase):", ""]
    for name in ("D_self_built", "D_minimal_prompt"):
        learn = results["conditions"][name].get("learning")
        if learn:
            lines.append(f"- {name}: {json.dumps(learn)}")
    lines += ["", "Task-phase meters:", ""]
    for name, r in results["conditions"].items():
        lines.append(f"- {name}: {json.dumps(r['task_meter'])}")
    return "\n".join(lines) + "\n"

"""The comparison experiment.

Question: does an agent that stocks its own knowledge base — research,
experiment, conclusions — actually do better than being handed one,
or is classic RAG fine? This experiment is built to be able to answer
"RAG is fine". See DESIGN.md §7 for the pre-registered hypotheses and
readings, written before any results.

Conditions (same domain, same questions, same driver, same task-time
retrieval depth):

* **A. No-KB control** — no corpus, no KB, no seed page at task time.
* **B. Terms-only** — the seed-terms page in the prompt; no KB.
* **C. Handed KB (strong RAG)** — KB pre-filled by the host with
  best-practice chunking of the FULL corpus; no learning phase.
* **D. Self-built KB** — the agent builds its KB in a budgeted learning
  phase (search + experiments + conclusions), then is tasked on it.
  D's learning spend is metered and reported as part of D's cost.

Per-category scores (a_documented / b_partial / c_blackbox) are
reported alongside totals, so a reader can reweight the categories
however they judge representative.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .domain import generate_domain, load_seed_terms, score_answer, write_domain
from .drivers import ScriptedDriver
from .embeddings import Embedder, HashingEmbedder
from .learn import Budget, make_learning_context, run_learning
from .store import KnowledgeBase, chunk_text
from .task import TaskAgent

CONDITIONS = ("A_no_kb", "B_terms_only", "C_handed_rag", "D_self_built")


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
    driver = driver or ScriptedDriver()
    from .prompts import agent_prompt_sha256
    results: dict = {"domain": domain.name, "seed": seed,
                     "agent_prompt_sha256": agent_prompt_sha256(),
                     "n_questions": len(questions), "conditions": {}}

    # A: no KB, no seed page. The TaskAgent is constructed with kb=None —
    # there is no corpus path anywhere in this condition.
    agent_a = TaskAgent(driver, kb=None)
    results["conditions"]["A_no_kb"] = {**_run_tasks(agent_a, questions),
                                        "learning": None, "kb_entries": 0}

    # B: seed terms only.
    agent_b = TaskAgent(driver, kb=None, seed_terms_text=seed_text)
    results["conditions"]["B_terms_only"] = {**_run_tasks(agent_b, questions),
                                             "learning": None, "kb_entries": 0}

    # C: handed KB — strong RAG baseline. Full corpus, paragraph-aligned
    # chunks, same retrieval depth at task time as D.
    kb_c = KnowledgeBase(out / "cond_c" / "kb.sqlite", embedder)
    from .tools import CorpusSearch
    corpus = CorpusSearch(corpus_dir)
    for doc_id, text in corpus.docs.items():
        for chunk in chunk_text(text):
            kb_c.add(chunk, kind="source", source=doc_id, query="host-prefill")
    agent_c = TaskAgent(driver, kb=kb_c)
    results["conditions"]["C_handed_rag"] = {**_run_tasks(agent_c, questions),
                                             "learning": None,
                                             "kb_entries": kb_c.count(),
                                             "kb_by_kind": kb_c.count_by_kind()}

    # D: self-built KB in a budgeted learning phase, then tasked.
    budget = Budget(max_search_calls=80, max_experiment_calls=40,
                    max_entries=500, max_seconds=900)
    ctx = make_learning_context(out / "cond_d", corpus_dir, embedder,
                                budget=budget,
                                simulator_path=domain_dir / "simulator.py")
    learning_summary = run_learning(driver, seed_terms, ctx)
    agent_d = TaskAgent(driver, kb=ctx.kb)
    results["conditions"]["D_self_built"] = {**_run_tasks(agent_d, questions),
                                             "learning": learning_summary,
                                             "kb_entries": ctx.kb.count(),
                                             "kb_by_kind": ctx.kb.count_by_kind()}

    (out / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
    (out / "RESULTS.md").write_text(render_results_md(results), encoding="utf-8")
    return results


def render_results_md(results: dict) -> str:
    lines = [f"# Comparison results — {results['domain']}", "",
             f"Questions: {results['n_questions']} (seed {results['seed']})", "",
             "| Condition | Total | a_documented | b_partial | c_blackbox | KB entries |",
             "|---|---|---|---|---|---|"]
    for name, r in results["conditions"].items():
        cats = r["per_category"]
        def fmt(cat: str) -> str:
            v = cats.get(cat)
            return f"{v['correct']}/{v['total']}" if v else "–"
        lines.append(
            f"| {name} | {r['correct']}/{r['total']} ({r['score']:.0%}) "
            f"| {fmt('a_documented')} | {fmt('b_partial')} | {fmt('c_blackbox')} "
            f"| {r['kb_entries']} |")
    lines += ["", "Learning cost (condition D only; A/B/C have no learning phase):", ""]
    learn = results["conditions"]["D_self_built"].get("learning")
    if learn:
        lines.append(f"```json\n{json.dumps(learn, indent=2)}\n```")
    lines += ["", "Task-phase meters:", ""]
    for name, r in results["conditions"].items():
        lines.append(f"- {name}: {json.dumps(r['task_meter'])}")
    return "\n".join(lines) + "\n"

#!/usr/bin/env python3
"""Smoke test for the Lantern instance pack — no real model.

Runs the instance's learning phase end to end through the harness's
real machinery (LLMDriver + LearningContext + KnowledgeBase) with a
deterministic mock chat function injected into LLMDriver — the same
seam the harness's own tests use (tests/test_selfstock.py). The
mock follows David's learning prompt's loop in miniature:

    search -> read -> store        (research)
    search -> read -> store
    probe  (experiment against the real Lantern system,
            via instances/lantern/lantern_probe.py)
    conclude (citing the experiment entry, numbers taken from
              the actual observation)
    done

It proves the loop executes against the pack as shipped: searches
fire on the instance corpus, the experiment runs against the
protocol system, and the instance's own KB ends up holding source,
experiment, and conclusion entries with provenance intact. It
proves nothing about any model's judgement — the real-model run
is the next step, on purpose.

Usage:
    python3 instances/lantern/build_corpus.py   # first
    python3 instances/lantern/smoke_test.py
Writes instances/lantern/smoke-results.json and the smoke agent's
KB under instances/lantern/agents/smoke/ (runtime artefact).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "src"))

from selfstock.domain import load_seed_terms                 # noqa: E402
from selfstock.drivers import LLMDriver                      # noqa: E402
from selfstock.embeddings import HashingEmbedder             # noqa: E402
from selfstock.learn import Budget, make_learning_context, run_learning  # noqa: E402

ADAPTER = HERE / "lantern_probe.py"
AGENT_DIR = HERE / "agents" / "smoke"

PROBE_CODE = (
    "import subprocess, sys\n"
    f"proc = subprocess.run([sys.executable, {str(ADAPTER)!r}, 'kiln-coupling'], "
    "capture_output=True, text=True)\n"
    "print(proc.stdout.strip())\n"
    "print(proc.stderr.strip(), file=sys.stderr)\n"
)


class MockChat:
    """Deterministic stand-in for a model: a fixed action script,
    except the conclusion, whose numbers are parsed from the real
    experiment observation the driver hands back."""

    def __init__(self) -> None:
        self.step = 0
        self.exp_entry: int | None = None
        self.observation: dict | None = None

    def __call__(self, messages: list[dict]) -> str:
        last = messages[-1]["content"] if messages else ""
        m = re.search(r"experiment entry (\d+): (\{.*)", last, re.S)
        if m:
            self.exp_entry = int(m.group(1))
            self.observation = json.loads(m.group(2))
        self.step += 1
        actions = [
            {"action": "search",
             "query": "HELLO CHALLENGE AUTH WELCOME handshake session"},
            {"action": "read", "doc_id": "docs-protocol-spec"},
            {"action": "store", "doc_id": "docs-protocol-spec"},
            {"action": "search",
             "query": "kiln heat dial fuel flow temperature bake"},
            {"action": "read", "doc_id": "docs-kiln-guide"},
            {"action": "store", "doc_id": "docs-kiln-guide"},
            {"action": "probe", "code": PROBE_CODE},
            None,  # conclusion is built from the observation
            {"action": "done"},
        ]
        action = actions[self.step - 1] if self.step <= len(actions) else {"action": "done"}
        if action is None:
            obs = self.observation or {}
            text = (
                "Experiment-derived: with the heat dial held at "
                f"{obs.get('heat_dial')} for {obs.get('seconds')}s, fuel flow 0 "
                f"gave {obs.get('fuel_flow_0_temperature_c')} C and fuel flow 90 "
                f"gave {obs.get('fuel_flow_90_temperature_c')} C — fuel flow "
                "raises kiln temperature at a fixed heat dial (observed via "
                "lantern_probe.py kiln-coupling against the protocol system)."
            )
            return json.dumps({"action": "conclude", "text": text,
                               "evidence": [self.exp_entry]})
        return json.dumps(action)


def main() -> int:
    corpus_dir = HERE / "corpus"
    if not corpus_dir.is_dir():
        print("corpus missing — run build_corpus.py first", file=sys.stderr)
        return 2
    seed_terms = load_seed_terms(HERE / "seed_terms.md")
    if AGENT_DIR.exists():
        import shutil
        shutil.rmtree(AGENT_DIR)
    ctx = make_learning_context(
        AGENT_DIR, corpus_dir, HashingEmbedder(),
        budget=Budget(max_search_calls=80, max_experiment_calls=40,
                      max_entries=500, max_seconds=900),
        simulator_path=ADAPTER)
    driver = LLMDriver(chat_fn=MockChat(), learn_prompt="prompt_selfstock")
    summary = run_learning(driver, seed_terms, ctx)

    entries = ctx.kb.all_entries()
    by_kind = ctx.kb.count_by_kind()
    conclusions = [e for e in entries if e.kind == "conclusion"]
    checks = {
        "searches_fired": summary["search_calls"] >= 2,
        "experiments_attempted": summary["experiment_calls"] >= 1,
        "experiments_executed": summary.get("experiments_executed", 0) >= 1,
        "sources_stored": by_kind.get("source", 0) >= 1,
        "experiment_evidence_stored":
            len(summary.get("executed_experiment_entry_ids", [])) >= 1,
        "conclusions_written": len(conclusions) >= 1,
        "conclusions_cite_evidence": all(e.derived_from for e in conclusions),
    }
    result = {
        "instance": "lantern",
        "driver": "LLMDriver + deterministic MockChat (no real model)",
        "prompt": "prompt_selfstock",
        "seed_terms": len(seed_terms),
        "meter": summary,
        "kb_entries_by_kind": by_kind,
        "conclusions": [{"id": e.id, "derived_from": e.derived_from,
                         "text": e.text} for e in conclusions],
        "checks": checks,
        "pass": all(checks.values()),
    }
    (HERE / "smoke-results.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

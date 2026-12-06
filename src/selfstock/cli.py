"""Command line: generate a domain, run learning, run the experiment."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .domain import generate_domain, load_seed_terms, write_domain
from .drivers import LLMDriver, ScriptedDriver
from .embeddings import default_embedder
from .experiment import run_experiment
from .learn import Budget, make_learning_context, run_learning
from .store import KnowledgeBase
from .task import TaskAgent


def _driver(name: str):
    if name == "llm":
        return LLMDriver()
    return ScriptedDriver()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="selfstock")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_gen = sub.add_parser("generate", help="generate a synthetic domain")
    p_gen.add_argument("out")
    p_gen.add_argument("--seed", type=int, default=1234)

    p_learn = sub.add_parser("learn", help="run a learning phase")
    p_learn.add_argument("domain_dir")
    p_learn.add_argument("agent_dir")
    p_learn.add_argument("--driver", choices=["scripted", "llm"], default="scripted")

    p_ask = sub.add_parser("ask", help="ask a question of a built knowledge base")
    p_ask.add_argument("agent_dir")
    p_ask.add_argument("question")
    p_ask.add_argument("--driver", choices=["scripted", "llm"], default="scripted")

    p_exp = sub.add_parser("experiment", help="run the comparison experiment")
    p_exp.add_argument("out")
    p_exp.add_argument("--seed", type=int, default=1234)
    p_exp.add_argument("--driver", choices=["scripted", "llm"], default="scripted")

    args = parser.parse_args(argv)

    if args.cmd == "generate":
        info = write_domain(generate_domain(seed=args.seed), args.out)
        print(json.dumps(info, indent=2))
        return 0

    if args.cmd == "learn":
        domain_dir = Path(args.domain_dir)
        seed_terms = load_seed_terms(domain_dir / "seed_terms.md")
        ctx = make_learning_context(
            args.agent_dir, domain_dir / "corpus", default_embedder(),
            budget=Budget(max_search_calls=80, max_experiment_calls=40, max_entries=500),
            simulator_path=domain_dir / "simulator.py")
        summary = run_learning(_driver(args.driver), seed_terms, ctx)
        print(json.dumps(summary, indent=2))
        return 0

    if args.cmd == "ask":
        kb = KnowledgeBase(Path(args.agent_dir) / "kb.sqlite", default_embedder())
        agent = TaskAgent(_driver(args.driver), kb=kb)
        print(agent.answer(args.question))
        return 0

    if args.cmd == "experiment":
        try:
            driver = _driver(args.driver)
        except RuntimeError as exc:
            print(f"cannot run: {exc}", file=sys.stderr)
            return 2
        results = run_experiment(args.out, seed=args.seed, driver=driver)
        for name, r in results["conditions"].items():
            print(f"{name}: {r['correct']}/{r['total']} ({r['score']:.0%})  "
                  f"per-category: { {k: v['score'] for k, v in r['per_category'].items()} }")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

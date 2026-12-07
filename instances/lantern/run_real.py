#!/usr/bin/env python3
"""Real-model learning run for the Lantern instance — condition D.

The smoke test (smoke_test.py) proves the learning loop with a
deterministic mock. This is the same loop with a real model: an
LLMDriver whose chat function calls an OpenAI-compatible endpoint
(the harness's own _openai_chat_fn shape — temperature 0 — pointed
at a local server instead of api.openai.com).

First real run (2026-12-06): NVIDIA Nemotron 3 Nano 30B-A3B (NVFP4)
served by vLLM 0.29.0 on the DGX Spark (readytorumble), harness and
experiment surface running on the Spark against the Lantern system
deployed there. The instance gets exactly what instance.json
promises: David's prompt_selfstock.md loaded as-is, the seed-terms
page, the 17-document corpus, the lantern_probe.py bench surface,
and the instance budget (80 searches / 40 experiments / 500 entries
/ 900 s). Nothing about the loop is special-cased for this model.

Usage:
    python3 instances/lantern/run_real.py \
        [--base-url http://127.0.0.1:8000/v1] \
        [--model NVIDIA-Nemotron-3-Nano-30B-A3B-NVFP4] \
        [--agent-name nemotron3-nano-spark]

Writes instances/lantern/run-real-results.json and the agent's KB
under instances/lantern/agents/<agent-name>/ (runtime artefact).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "src"))

from selfstock.domain import load_seed_terms                 # noqa: E402
from selfstock.drivers import LLMDriver, tool_protocol       # noqa: E402
from selfstock.embeddings import HashingEmbedder             # noqa: E402
from selfstock.learn import Budget, make_learning_context, run_learning  # noqa: E402
from selfstock.tools import WebResearch                      # noqa: E402

ADAPTER = HERE / "lantern_probe.py"


def make_chat_fn(base_url: str, model: str, transcript_path: Path | None = None,
                 temperature: float = 0.0):
    """OpenAI-compatible chat function, mirroring the harness's own
    _openai_chat_fn against a local endpoint. Temperature is a
    per-request driver parameter (the instance's registered value
    is 0; a settings arm may vary exactly this one knob, recorded in
    the run record). Every exchange is tee'd to a JSONL transcript
    so the run is auditable action by action (the KB alone does not
    show rejected actions or the observations the driver returned)."""
    calls = {"n": 0}
    transcript = open(transcript_path, "w", encoding="utf-8") \
        if transcript_path else None

    def chat(messages: list[dict]) -> str:
        calls["n"] += 1
        body = json.dumps({"model": model, "messages": messages,
                           "temperature": temperature,
                           "max_tokens": 4096}).encode("utf-8")
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(
                    f"{base_url}/chat/completions",
                    data=body,
                    headers={"Authorization": "Bearer local",
                             "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=300) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                msg = payload["choices"][0]["message"]
                content = msg.get("content") or msg.get("reasoning_content") or ""
                print(f"[chat {calls['n']}] reply {len(content)} chars",
                      file=sys.stderr, flush=True)
                if transcript:
                    transcript.write(json.dumps({
                        "n": calls["n"],
                        "observation_in": messages[-1]["content"],
                        "reply": content}) + "\n")
                    transcript.flush()
                return content
            except Exception as exc:  # noqa: BLE001 - retry, then surface
                last_exc = exc
                print(f"[chat {calls['n']}] attempt {attempt + 1} failed: {exc}",
                      file=sys.stderr, flush=True)
                time.sleep(5)
        raise RuntimeError(f"chat call failed after retries: {last_exc}")

    return chat


def served_model_info(base_url: str) -> dict:
    req = urllib.request.Request(f"{base_url}/models",
                                 headers={"Authorization": "Bearer local"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--model", default="NVIDIA-Nemotron-3-Nano-30B-A3B-NVFP4")
    ap.add_argument("--agent-name", default="nemotron3-nano-spark")
    ap.add_argument("--temperature", type=float, default=0.0,
                    help="sampling temperature (registered value: 0; "
                         "vary only as a named settings arm)")
    ap.add_argument("--decomposition", action="store_true",
                    help="require the decomposition + gap-analysis layer "
                         "(David, 2026-12-07): a stored decomposition "
                         "artifact before probing, every experiment "
                         "tagged verify / gap_discovery / gap_closure "
                         "citing the item it serves. A method "
                         "component, recorded in the run record.")
    ap.add_argument("--web", action="store_true",
                    help="enable web research (David, 2026-12-07): "
                         "web search + page fetch alongside corpus "
                         "search, for the seed page's craft/method "
                         "terms the local corpus cannot cover. The "
                         "project's own repositories are blocklisted "
                         "in the tool; refusals land in the record.")
    ap.add_argument("--max-web-calls", type=int, default=60,
                    help="web budget: search + fetch calls share this "
                         "cap (default 60; only with --web)")
    args = ap.parse_args()

    corpus_dir = HERE / "corpus"
    if not corpus_dir.is_dir():
        print("corpus missing — run build_corpus.py first", file=sys.stderr)
        return 2

    info = served_model_info(args.base_url)
    served_ids = [m["id"] for m in info.get("data", [])]
    if args.model not in served_ids:
        print(f"model {args.model!r} not served; endpoint has {served_ids}",
              file=sys.stderr)
        return 2

    seed_terms = load_seed_terms(HERE / "seed_terms.md")
    agent_dir = HERE / "agents" / args.agent_name
    if agent_dir.exists():
        import shutil
        shutil.rmtree(agent_dir)
    ctx = make_learning_context(
        agent_dir, corpus_dir, HashingEmbedder(),
        budget=Budget(max_search_calls=80, max_experiment_calls=40,
                      max_entries=500, max_seconds=900,
                      max_web_calls=args.max_web_calls if args.web else 0),
        simulator_path=ADAPTER,
        require_decomposition=args.decomposition,
        web=WebResearch() if args.web else None)
    transcript_path = agent_dir / "transcript.jsonl"
    driver = LLMDriver(
        chat_fn=make_chat_fn(args.base_url, args.model, transcript_path,
                             temperature=args.temperature),
        learn_prompt="prompt_selfstock")

    started = datetime.now(timezone.utc)
    t0 = time.time()
    summary = run_learning(driver, seed_terms, ctx)
    duration = time.time() - t0
    finished = datetime.now(timezone.utc)

    entries = ctx.kb.all_entries()
    by_kind = ctx.kb.count_by_kind()
    conclusions = [e for e in entries if e.kind == "conclusion"]
    experiments = [e for e in entries if e.kind == "experiment"]
    kb_path = agent_dir / "kb.sqlite"
    kb_sha = hashlib.sha256(kb_path.read_bytes()).hexdigest()
    checks = {
        "searches_fired": summary["search_calls"] >= 1,
        "experiments_attempted": summary["experiment_calls"] >= 1,
        # Attempted is not executed: a run whose constructions all
        # failed has experimented on paper only. The pass requires
        # at least one experiment that actually ran and measured,
        # with its evidence stored (run 3's defect, 2026-12-07:
        # 15 attempts, 0 executions, checks all green).
        "experiments_executed": summary.get("experiments_executed", 0) >= 1,
        "sources_stored": by_kind.get("source", 0) >= 1,
        "experiment_evidence_stored":
            len(summary.get("executed_experiment_entry_ids", [])) >= 1,
        "conclusions_written": len(conclusions) >= 1,
        "conclusions_cite_evidence": bool(conclusions) and
            all(e.derived_from for e in conclusions),
    }
    result = {
        "instance": "lantern",
        "condition": "D_self_built",
        "driver": "LLMDriver + real model via OpenAI-compatible endpoint",
        "model_requested": args.model,
        "served_models": served_ids,
        "endpoint": args.base_url,
        "prompt": "prompt_selfstock",
        "decomposition_required": bool(args.decomposition),
        "tool_protocol_sha256": hashlib.sha256(
            tool_protocol(args.web).encode("utf-8")).hexdigest(),
        "web_research": {
            "enabled": bool(args.web),
            "max_web_calls": args.max_web_calls if args.web else 0,
            **summary["web"],
            "stored_sources": [
                {"id": e.id, "url": e.source, "query": e.query}
                for e in entries
                if e.kind == "source" and e.source.startswith("http")],
        },
        "seed_terms": len(seed_terms),
        "started_utc": started.isoformat(),
        "finished_utc": finished.isoformat(),
        "duration_s": round(duration, 1),
        "meter": summary,
        "kb_entries_by_kind": by_kind,
        "kb": {"path": str(kb_path), "sha256": kb_sha,
               "bytes": kb_path.stat().st_size},
        "transcript": {"path": str(transcript_path),
                       "sha256": hashlib.sha256(
                           transcript_path.read_bytes()).hexdigest(),
                       "bytes": transcript_path.stat().st_size},
        "serving": {"note": "vLLM OpenAI-compatible endpoint; reasoning "
                            "models must be served with their reasoning "
                            "parser (here --reasoning-parser nemotron_v3) "
                            "so message.content carries the model's answer "
                            "in the harness's documented shape",
                    "temperature": args.temperature, "max_tokens": 4096},
        "conclusions": [{"id": e.id, "derived_from": e.derived_from,
                         "text": e.text} for e in conclusions],
        "checks": checks,
        "pass": all(checks.values()),
    }
    (HERE / "run-real-results.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=2))
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

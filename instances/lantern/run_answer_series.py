#!/usr/bin/env python3
"""Pose the test-phase question series to ONE knowledge base.

The series and scorer are run_test_phase.py's (built from
probes_rag.py's documented probes and HOLE_PROBES over holes.json,
ground truth from probe_holes.py's behavioural oracle). This runner
answers a single KB at a single temperature so the temperature
sweep can compare answers temp-to-temp, KB by KB. The KB is copied
before use; the original artefact is never mutated.

Usage:
    python3 instances/lantern/run_answer_series.py \
        --kb <kb.sqlite> --prompt prompt_selfstock \
        --temperature 0.7 --out <answers.json>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(HERE))

from run_real import make_chat_fn          # noqa: E402
from run_test_phase import ask_condition, build_series   # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True)
    ap.add_argument("--prompt", default="prompt_selfstock")
    ap.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--model", default="NVIDIA-Nemotron-3-Nano-30B-A3B-NVFP4")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    kb_path = Path(args.kb)
    if not kb_path.is_file():
        print(f"KB missing: {kb_path}", file=sys.stderr)
        return 2
    series = build_series()
    chat_fn = make_chat_fn(args.base_url, args.model,
                           temperature=args.temperature)
    answers = ask_condition(kb_path, args.prompt, series, chat_fn)
    totals: dict[str, dict] = {}
    for q in series:
        bucket = totals.setdefault(
            q["category"], {"correct": 0, "unknown": 0, "incorrect": 0,
                            "total": 0})
        bucket[answers[q["id"]]["verdict"]] += 1
        bucket["total"] += 1
    out = {
        "kb": {"path": str(kb_path),
               "sha256": hashlib.sha256(kb_path.read_bytes()).hexdigest(),
               "bytes": kb_path.stat().st_size},
        "prompt": args.prompt,
        "model": args.model,
        "temperature": args.temperature,
        "totals": totals,
        "answers": answers,
    }
    Path(args.out).write_text(json.dumps(out, indent=2) + "\n",
                              encoding="utf-8")
    print(json.dumps({"kb": str(kb_path), "temperature": args.temperature,
                      "totals": totals}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

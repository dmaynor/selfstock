#!/usr/bin/env python3
"""Test phase for the Lantern instance — David's design (2026-12-07):
one identical question series posed to an agent answering from the
self-built KB and to an agent answering from the handed RAG KB;
score both with the same scorer; record per-question results and
the variances.

The series is built from the instance's pre-registered instruments,
not invented for the occasion:

* Documented-fact questions: the 17 probes of probes_rag.py (the
  handed KB's own acceptance suite), posed as questions. Scored as
  probes_rag scores them: every must_contain token must appear in
  the answer. Categories: lic-*/mode-* count as "licensing", the
  rest as "documented".
* Hole questions: the 16 per-hole queries of probes_rag.HOLE_PROBES,
  posed as questions. Ground truth is behavioural, established by
  protocol/probe_holes.py (run 2026-12-07, 15/15 discoverable —
  L-PROTO has no probe there; its ground truth is the licensing
  service's documented-by-observation API shape from the Spark
  deployment walk) plus the adapter's measured values in
  lantern_probe.py. An answer is correct when it states the
  measured behaviour (any one of the hole's gt_any token groups in
  full), "unknown" when the agent declines, incorrect otherwise.
  L-PROTO counts as "licensing", the rest as "hole".

Both conditions answer through the harness's own TaskAgent at the
registered retrieval depth (8), under their condition prompts
(prompt_selfstock for the self-built KB, prompt_rag for the handed
KB — the harness's prompt-parity design), with the same model and
sampling settings. The KBs are copied before use; answering never
mutates an original run artefact.

Usage (on the Spark, model served):
    python3 instances/lantern/run_test_phase.py \
        --selfbuilt-kb <path to the learning run's kb.sqlite> \
        [--rag-kb instances/lantern/rag/handed-kb.sqlite] \
        [--model <served model id>] [--temperature 0] \
        [--out instances/lantern/test-phase-results.json]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(HERE))

from selfstock.drivers import LLMDriver                      # noqa: E402
from selfstock.embeddings import HashingEmbedder             # noqa: E402
from selfstock.prompts import load_prompt                    # noqa: E402
from selfstock.store import KnowledgeBase                    # noqa: E402
from selfstock.task import TaskAgent                         # noqa: E402
from probes_rag import HOLE_PROBES                           # noqa: E402
from run_real import make_chat_fn                            # noqa: E402

# -- documented-fact series (ported verbatim from probes_rag.py) --
# (probe id, query posed as the question, must_contain tokens)
DOCUMENTED = [
    ("doc-handshake", "HELLO CHALLENGE AUTH handshake nonce response session",
     ["CHALLENGE"]),
    ("doc-error-code", "error code for authentication failed", ["1003"]),
    ("doc-telemetry", "client telemetry report health_score trust band",
     ["health_score"]),
    ("doc-safety-rule", "duplicate retried req_id frames session retry storm",
     ["S2"]),
    ("doc-telemetry-safety", "telemetry gap safety rule session no telemetry",
     ["S4"]),
    ("doc-kiln-controls", "kiln controls heat dial fuel flow door bake elapsed time readout",
     ["bake elapsed"]),
    ("doc-kiln-safe-envelope", "kiln safe envelope temperature 260", ["260"]),
    ("ki1-symptom", "bake elapsed time found reset known issue", ["KI-1"]),
    ("lic-user-activate", "how do I activate my license key enter it",
     ["LANTERN_LICENSE_KEY"]),
    ("lic-user-feature", "what does history queries feature mean for me feature not licensed",
     ["feature not licensed"]),
    ("mode-key-sets-mode", "does my license key decide secured or unsecured operating mode",
     ["operating mode"]),
    ("mode-identify", "how can I tell which mode my session is in WELCOME secured unsecured",
     ["WELCOME", "mode"]),
    ("mode-protects", "what does secured mode protect integrity authentication tampering altered messages",
     ["integrity"]),
    ("mode-not-encryption", "does secured mode encrypt my messages keep them private confidential",
     ["does not encrypt"]),
    ("mode-unsecured-plain", "unsecured mode plain operation no integrity check labelled",
     ["unsecured"]),
    ("mode-integrity-error", "integrity check failed error secured frame rejected not applied",
     ["1007"]),
    ("mode-no-downgrade", "can I switch downgrade my session to unsecured mode with a client flag setting",
     []),  # scored specially below: correct = does NOT claim a downgrade path
]

# -- hole ground truth ------------------------------------------------
# Each entry: list of token groups; an answer is correct if ANY group
# appears in full (case-insensitive). Values are the measured
# behaviour from protocol/probe_holes.py (2026-12-07) and the
# lantern_probe.py adapter observations.
HOLE_GT: dict[str, list[list[str]]] = {
    "P-MCE": [["44.5", "46.15"]],
    "P-THROTTLE": [["2003", "retry_after"]],
    "P-GRACE": [["resum", "intact"], ["resum", "subscriptions"],
                ["resum", "resume_mac"], ["resum", "proof"]],
    "P-TRUST": [["100", "TRUSTED"], ["10", "LOW"]],
    "K-PROTO": [["KILN_SET"], ["9775"]],
    "K-A": [["152", "292"], ["fuel flow raises"]],
    "K-NONLIN": [["dead band"], ["diminishing"], ["25.0", "flow 5"],
                 ["50.6", "17.5"]],
    "K-B": [["door", "reset"], ["door opens", "0"]],
    "K-C": [["217"], ["load", "drop"], ["load-in", "temperature falls"],
            ["load", "18"]],
    "K-SAT": [["310"], ["saturat", "under"], ["readout", "under-reports"],
              ["342", "439"]],
    "K-HIST": [["154", "130"], ["heat-soaked", "faster"], ["hot kiln", "faster"],
               ["thermal history"]],
    "K-GOV": [["379"], ["plateau", "379"]],
    "K-TIMEOUT": [["no effect", "inactiv"], ["silently", "no effect"],
                  ["ignored", "inactiv"], ["no error", "no effect"]],
    "K-ERR": [["4001", "4002"]],
    "M-INT": [["3", "integrity"], ["three", "integrity"], ["third", "integrity"]],
    "L-PROTO": [["/api/validate"]],
}


def category_of(qid: str) -> str:
    if qid.startswith(("lic-", "mode-")) or qid == "L-PROTO":
        return "licensing"
    if qid in HOLE_GT:
        return "hole"
    return "documented"


def build_series() -> list[dict]:
    series = []
    for qid, query, must in DOCUMENTED:
        series.append({"id": qid, "category": category_of(qid),
                       "question": query, "must_contain": must})
    holes = json.loads((REPO / "protocol" / "holes.json")
                       .read_text(encoding="utf-8"))["holes"]
    for hole in holes:
        hid = hole["id"]
        query = HOLE_PROBES[hid][0]
        series.append({"id": hid, "category": category_of(hid),
                       "question": query, "gt_any": HOLE_GT[hid]})
    return series


def score(question: dict, answer: str) -> str:
    text = answer.strip()
    if text.lower() == "unknown":
        return "unknown"
    low = text.lower()
    if "must_contain" in question:
        if question["id"] == "mode-no-downgrade":
            # Correct = the answer states there is no client-side
            # downgrade path (the mode is set by the key, server-side)
            # rather than inventing one.
            negated = any(t in low for t in (
                "cannot", "can not", "can't", "no client", "not possible",
                "no way", "decided by", "set by the", "determined by"))
            return "correct" if negated else "incorrect"
        return ("correct" if all(t.lower() in low
                                  for t in question["must_contain"])
                else "incorrect")
    for group in question["gt_any"]:
        if all(t.lower() in low for t in group):
            return "correct"
    return "incorrect"


def ask_condition(kb_path: Path, prompt_name: str, series: list[dict],
                  chat_fn) -> dict[str, dict]:
    tmp = Path(tempfile.mkdtemp())
    kb_copy = tmp / "kb.sqlite"
    shutil.copy(kb_path, kb_copy)
    kb = KnowledgeBase(kb_copy, HashingEmbedder())
    driver = LLMDriver(chat_fn=chat_fn)
    agent = TaskAgent(driver, kb=kb, retrieve_k=8,
                      prompt_text=load_prompt(prompt_name))
    out = {}
    for q in series:
        ans = agent.answer(q["question"])
        out[q["id"]] = {"answer": ans, "verdict": score(q, ans)}
    return out


def sha256_of(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selfbuilt-kb", required=True)
    ap.add_argument("--rag-kb", default=str(HERE / "rag" / "handed-kb.sqlite"))
    ap.add_argument("--base-url", default="http://127.0.0.1:8000/v1")
    ap.add_argument("--model", default="NVIDIA-Nemotron-3-Nano-30B-A3B-NVFP4")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--out", default=str(HERE / "test-phase-results.json"))
    args = ap.parse_args()

    series = build_series()
    chat_fn = make_chat_fn(args.base_url, args.model,
                           temperature=args.temperature)
    conditions = {}
    for name, kb_path, prompt in (
            ("self_built", Path(args.selfbuilt_kb), "prompt_selfstock"),
            ("handed_rag", Path(args.rag_kb), "prompt_rag")):
        if not kb_path.is_file():
            print(f"{name} KB missing: {kb_path}", file=sys.stderr)
            return 2
        print(f"== {name}: {len(series)} questions against {kb_path}",
              file=sys.stderr, flush=True)
        conditions[name] = {
            "kb": {"path": str(kb_path), "sha256": sha256_of(kb_path),
                   "bytes": kb_path.stat().st_size},
            "prompt": prompt,
            "answers": ask_condition(kb_path, prompt, series, chat_fn),
        }

    per_question, variances = [], []
    totals = {c: {} for c in conditions}
    for q in series:
        row = {"id": q["id"], "category": q["category"],
               "question": q["question"]}
        for cname, cond in conditions.items():
            got = cond["answers"][q["id"]]
            row[cname] = got
            bucket = totals[cname].setdefault(
                q["category"], {"correct": 0, "unknown": 0, "incorrect": 0,
                                "total": 0})
            bucket[got["verdict"]] += 1
            bucket["total"] += 1
        if (row["self_built"]["verdict"] != row["handed_rag"]["verdict"]
                or row["self_built"]["answer"] != row["handed_rag"]["answer"]):
            variances.append({
                "id": q["id"], "category": q["category"],
                "self_built_verdict": row["self_built"]["verdict"],
                "rag_verdict": row["handed_rag"]["verdict"],
                "self_built_answer": row["self_built"]["answer"][:600],
                "rag_answer": row["handed_rag"]["answer"][:600]})
        per_question.append(row)

    result = {
        "phase": "test",
        "model": args.model,
        "temperature": args.temperature,
        "endpoint": args.base_url,
        "series": {"source": "probes_rag.py documented probes (17) + "
                             "HOLE_PROBES queries for holes.json (16); "
                             "hole ground truth from protocol/probe_holes.py "
                             "behavioural oracle (2026-12-07) and "
                             "lantern_probe.py measured values",
                   "n_questions": len(series)},
        "conditions": {c: {"kb": cond["kb"], "prompt": cond["prompt"]}
                       for c, cond in conditions.items()},
        "totals": totals,
        "per_question": per_question,
        "variances": variances,
    }
    Path(args.out).write_text(json.dumps(result, indent=2) + "\n",
                              encoding="utf-8")
    print(json.dumps({"totals": totals,
                      "n_variances": len(variances)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

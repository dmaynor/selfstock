#!/usr/bin/env python3
"""Temperature sweep for the Lantern instance (David, 2026-12-07).

Single runs per setting cannot support a temperature claim — runs 3
and 4 at identical settings diverged completely, and run 5 at 0.7
changed strategy outright. This sweep holds everything frozen
(instance, prompt_selfstock, seed terms, corpus, budgets, the
CLARIFIED tool protocol) and varies only the sampling temperature:

    temperatures 0, 0.3, 0.7, 1.0  x  3 replicates, fresh KB per run

Stage 1 runs the learning phase per cell (run_real.py). Stage 2
poses the test-phase question series (run_answer_series.py) to an
agent answering from each run's KB at that run's temperature, plus
the handed RAG KB at every temperature as the fixed-KB control.
Stage 3 aggregates sweep-results.json: per-cell process features
(attempted / executed / system-measured under the tightened
criteria, construction families, an auditable strategy class) and
product scores (per-category verdicts), pooled per temperature,
with per-question cross-temperature variance.

Resumable: any cell whose artefact already exists is skipped, so a
interrupted sweep continues where it stopped. Failed runs are data
(a zero-measurement cell is a result, not an exception).

Usage (on the Spark, model served):
    nohup python3 instances/lantern/run_sweep.py \
        > ~/selfstock-run/logs/sweep.log 2>&1 &
"""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
SWEEP = HERE / "sweep"
TEMPS = [0.0, 0.3, 0.7, 1.0]
REPS = [1, 2, 3]


def tag(temp: float, rep: int | None = None) -> str:
    t = "t" + ("%g" % temp).replace(".", "")
    return f"{t}-r{rep}" if rep else t


def run(cmd: list[str], timeout: int) -> int:
    print("+", " ".join(cmd), flush=True)
    proc = subprocess.run(cmd, cwd=REPO, timeout=timeout)
    print(f"  -> rc {proc.returncode}", flush=True)
    return proc.returncode


# -- behaviour classification (auditable features, then a class) ------

def family_of(code: str) -> str:
    stripped = code.strip()
    # Shell text submitted as code (run 3's shape). It often *parses*
    # as Python expression soup and dies at runtime instead, so the
    # shape check comes before any compile test.
    if (re.match(r"^(python3?|ls|cat|cd|echo|pip3?)\s", stripped)
            and "import " not in stripped):
        return "shell-as-code"
    if "subprocess" in code or "os.system" in code or "Popen" in code:
        return "subprocess"
    if "sys.path" in code and "import" in code:
        return "path-import"
    if re.search(r"(from|import)\s+lantern", code):
        return "bare-import"
    if ("open(" in code or "read_text" in code or "getsource" in code
            or "inspect" in code):
        return "source-reading"
    try:
        compile(code, "<exp>", "exec")
    except SyntaxError:
        return "invalid-python"
    return "other"


def entry_measured(code: str, text: str) -> bool:
    """Did this stored experiment entry hold a system measurement?"""
    for m in re.finditer(r"\{[^{}]*\"probe\"[^{}]*\}", text):
        try:
            obs = json.loads(m.group(0))
        except ValueError:
            continue
        if "error" not in obs:
            return True
    if re.search(r"Kiln\(|LanternClient\(|\.publish\(|\.telemetry\(", code):
        for m in re.finditer(r"\{[^{}]*\}", text):
            try:
                obs = json.loads(m.group(0))
            except ValueError:
                continue
            if ("error" not in obs
                    and any(isinstance(v, (int, float)) for v in obs.values())):
                return True
    return False


def analyse_kb(kb_path: Path) -> dict:
    db = sqlite3.connect(kb_path)
    rows = db.execute(
        "select id, run, text from entries where kind='experiment' order by id"
    ).fetchall()
    kinds = dict(db.execute(
        "select kind, count(*) from entries group by kind").fetchall())
    fams = [family_of(run or "") for _, run, _ in rows]
    measured = sum(1 for _, run_, text in rows if entry_measured(run_ or "", text or ""))
    return {"entries_by_kind": kinds, "attempts": len(rows),
            "families": fams, "system_measured": measured}


def strategy_class(feat: dict, executed: int) -> str:
    if feat["system_measured"] >= 1:
        return "invocation"
    if feat["attempts"] == 0:
        return "no-experiments"
    if executed >= 1 and "source-reading" in feat["families"]:
        return "introspection"
    if feat["attempts"] >= 3:
        modal = max(set(feat["families"]), key=feat["families"].count)
        if feat["families"].count(modal) / feat["attempts"] >= 0.6:
            return "fixation"
    return "mixed"


# -- stages ------------------------------------------------------------

def stage_learning() -> dict:
    cells = {}
    for temp in TEMPS:
        for rep in REPS:
            t = tag(temp, rep)
            agent = f"sweep-{t}"
            results_path = SWEEP / f"{t}.results.json"
            kb_path = HERE / "agents" / agent / "kb.sqlite"
            if results_path.exists() and kb_path.exists():
                print(f"[{t}] learning already done, skipping", flush=True)
            else:
                src = HERE / "run-real-results.json"
                before = src.stat().st_mtime if src.exists() else 0.0
                rc = run([sys.executable, str(HERE / "run_real.py"),
                          "--agent-name", agent,
                          "--temperature", str(temp)], timeout=2400)
                # Copy only if THIS run rewrote the results file —
                # never mislabel a previous run's record as this cell's.
                if src.exists() and src.stat().st_mtime > before:
                    results_path.write_text(src.read_text(encoding="utf-8"),
                                            encoding="utf-8")
                print(f"[{t}] learning rc={rc}", flush=True)
            if results_path.exists():
                cells[t] = json.loads(results_path.read_text(encoding="utf-8"))
    return cells


def stage_answers(cells: dict) -> dict:
    answers = {}
    jobs = []
    for temp in TEMPS:
        for rep in REPS:
            t = tag(temp, rep)
            if t in cells:
                jobs.append((t, Path(cells[t]["kb"]["path"]),
                             "prompt_selfstock", temp))
        jobs.append((f"rag-{tag(temp)}", HERE / "rag" / "handed-kb.sqlite",
                     "prompt_rag", temp))
    for name, kb_path, prompt, temp in jobs:
        out = SWEEP / f"{name}.answers.json"
        if out.exists():
            print(f"[{name}] answers already done, skipping", flush=True)
        else:
            run([sys.executable, str(HERE / "run_answer_series.py"),
                 "--kb", str(kb_path), "--prompt", prompt,
                 "--temperature", str(temp), "--out", str(out)],
                timeout=3600)
        if out.exists():
            answers[name] = json.loads(out.read_text(encoding="utf-8"))
    return answers


def aggregate(cells: dict, answers: dict) -> dict:
    per_cell = {}
    for temp in TEMPS:
        for rep in REPS:
            t = tag(temp, rep)
            if t not in cells:
                continue
            res = cells[t]
            feat = analyse_kb(Path(res["kb"]["path"]))
            executed = res["meter"].get("experiments_executed", 0)
            per_cell[t] = {
                "temperature": temp, "rep": rep,
                "duration_s": res["duration_s"],
                "searches": res["meter"]["search_calls"],
                "attempted": res["meter"]["experiment_calls"],
                "executed": executed,
                "system_measured": feat["system_measured"],
                "entries_by_kind": feat["entries_by_kind"],
                "families": feat["families"],
                "strategy_class": strategy_class(feat, executed),
                "conclusions": [c["text"] for c in res["conclusions"]],
                "kb": res["kb"],
                "tool_protocol_sha256": res.get("tool_protocol_sha256"),
                "answers_totals": (answers.get(t) or {}).get("totals"),
            }
    pooled: dict[str, dict] = {}
    for temp in TEMPS:
        rows = [c for c in per_cell.values() if c["temperature"] == temp]
        pooled[tag(temp)] = {
            "runs": len(rows),
            "runs_with_measurement": sum(
                1 for r in rows if r["system_measured"] >= 1),
            "mean_attempted": (sum(r["attempted"] for r in rows) / len(rows)
                               if rows else 0),
            "mean_executed": (sum(r["executed"] for r in rows) / len(rows)
                              if rows else 0),
            "mean_system_measured": (sum(r["system_measured"] for r in rows)
                                     / len(rows) if rows else 0),
            "strategy_classes": [r["strategy_class"] for r in rows],
        }
    # per-question cross-temperature verdict variance (self-built KBs)
    qids: list[str] = []
    for a in answers.values():
        for qid in a["answers"]:
            if qid not in qids:
                qids.append(qid)
    variance = []
    for qid in qids:
        by_temp = {}
        for temp in TEMPS:
            verdicts = []
            for rep in REPS:
                a = answers.get(tag(temp, rep))
                if a and qid in a["answers"]:
                    verdicts.append(a["answers"][qid]["verdict"])
            by_temp[tag(temp)] = verdicts
        correct_rates = {
            t: (v.count("correct") / len(v) if v else None)
            for t, v in by_temp.items()}
        rates = [r for r in correct_rates.values() if r is not None]
        if rates and max(rates) - min(rates) > 0:
            variance.append({"question": qid, "correct_rate_by_temp":
                             correct_rates, "verdicts_by_temp": by_temp})
    return {"cells": per_cell, "pooled_by_temperature": pooled,
            "rag_answers": {k: v.get("totals") for k, v in answers.items()
                            if k.startswith("rag-")},
            "question_variance": variance}


def main() -> int:
    SWEEP.mkdir(exist_ok=True)
    cells = stage_learning()
    answers = stage_answers(cells)
    out = aggregate(cells, answers)
    out["design"] = {
        "temperatures": TEMPS, "replicates": REPS,
        "frozen": "instance, prompt_selfstock, seed terms, corpus, "
                  "budgets, clarified tool protocol; fresh KB per run",
        "answering": "each KB answered at its own run's temperature; "
                     "handed RAG KB answered at every temperature as "
                     "the fixed-KB control",
    }
    (SWEEP / "sweep-results.json").write_text(
        json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out["pooled_by_temperature"], indent=2))
    print("sweep complete:", SWEEP / "sweep-results.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

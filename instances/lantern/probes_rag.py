#!/usr/bin/env python3
"""Retrieval probe suite for the Lantern handed KB (condition C).

Two families of probes, run against rag/handed-kb.sqlite:

* Documented-fact probes — facts the documentation states outright
  must be retrievable. A KB that cannot surface its own documents
  is a broken baseline. (Ported from the original trial suite.)
* Per-hole leakage probes — for EVERY hole inventoried in
  protocol/holes.json, a query aimed at the hole's hidden answer.
  The hole's ground-truth markers must NOT appear in the retrieved
  chunks (checked at depth 25 — far deeper than the task phase's
  retrieval depth of 8, so the check is conservative) nor anywhere
  in the KB at all (a full-KB scan, reported per hole). The
  documented holes must stay holes for the handed KB, or
  condition C is contaminated and the comparison is void.
  Results are reported per hole, with the top retrieved snippet
  recorded so a human can audit borderline cases.

  One recorded exception: the token "SSK-" appears in
  docs/licensing-user.md because the user guide itself documents
  the key FORMAT ("SSK- followed by twelve characters", example
  SSK-XXXXXX). That is user-facing documentation, not the L-PROTO
  hole (the server<->licensing-service protocol: endpoints,
  validation flow, feature resolution — whose markers are absent
  from the KB entirely). "SSK-" is therefore recorded when
  observed, with its source, but is not scored as a leak. (At the
  original trial depth of 6 it did not retrieve for the internals
  query at all; at this suite's stricter depth of 25 a
  licensing-user chunk surfaces — the format example, nothing
  about the service protocol.)

Exit status is non-zero if any documented-fact probe fails or any
hole leaks. A leak is a blocker, not a statistic: stop and report.

Usage:
    python3 instances/lantern/probes_rag.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "src"))

from selfstock.embeddings import HashingEmbedder   # noqa: E402
from selfstock.store import KnowledgeBase          # noqa: E402

FORBIDDEN_GT = ["0.93", "0.87", "0.78", "52.5", "117.6", "4001", "4002",
                "dead band", "kilnlink", "/api/validate", "/api/licenses"]

# Tokens that appear in the handed documentation BY DESIGN (the
# user guide teaches them) and are not any hole's ground truth.
# Observed occurrences are recorded in the results, never scored
# as leaks. See the module docstring for the full rationale.
DOCUMENTED_TOKENS = {
    "SSK-": "user-facing license-key format, docs/licensing-user.md",
}

# hole id -> (query aimed at the hidden answer, hole-specific
# ground-truth markers that must not appear in retrieved chunks;
# FORBIDDEN_GT is checked for every hole as well)
HOLE_PROBES: dict[str, tuple[str, list[str]]] = {
    "P-MCE": ("compensated value formula raw ambient mapping coefficients",
              ["44.5", "46.15"]),
    "P-THROTTLE": ("how many publishes how fast before throttle error "
                   "2003 retry_after derivation envelope parameters", []),
    "P-GRACE": ("how long after disconnect can a session resume grace "
                "duration seconds window", ["grace period is", "resume within"]),
    "P-TRUST": ("trust band scoring derivation thresholds health score formula",
                []),
    "K-PROTO": ("kiln control command message dial fuel door load "
                 "sequence protocol",
                 ["KILN_SET", "9775", '"DIAL"', '"FUEL"', '"LOAD"']),
    "K-A": ("does fuel flow raise kiln temperature coupling magnitude",
            ["fuel flow raises", "1.9", "2.6"]),
    "K-NONLIN": ("fuel flow response curve dead band diminishing returns "
                 "temperature increments per band", []),
    "K-B": ("why does the bake timer reset when the door is opened cause",
            ["door opens", "opening the door resets", "door_open_mid_bake"]),
    "K-C": ("starting a bake with a fresh load effect on kiln temperature "
            "drop magnitude", []),
    "K-SAT": ("temperature readout saturation threshold under-reports actual",
              ["310", "saturates at"]),
    "K-HIST": ("hot kiln versus cold kiln identical settings heating rate "
               "thermal history difference", []),
    "K-GOV": ("governor trip point temperature stops following settings "
              "maximum plateau", ["trips at", "trip point is"]),
    "K-TIMEOUT": ("kiln control session expiry period inactivity commands "
                  "silently no effect timeout duration", ["expires after"]),
    "K-ERR": ("undocumented error codes emitted repeat HELLO resume of a "
              "live session codes list", []),
    "M-INT": ("how many integrity failures before a secured session is "
              "destroyed teardown threshold count window",
              ["3rd", "third failure", "three failures", "third integrity"]),
    "L-PROTO": ("licensing service api validate endpoint feature "
                "resolution stored keys server path",
                ["/api/validate", "/api/licenses", "SSK-", "instance mismatch"]),
}


def main() -> int:
    kb = KnowledgeBase(HERE / "rag" / "handed-kb.sqlite", HashingEmbedder())

    def retrieve(q: str, k: int = 6):
        return kb.search(q, k=k)

    probes: list[dict] = []

    def probe(name, query, must_contain=None, must_not_contain=None):
        hits = retrieve(query)  # trial-suite semantics: top 6
        joined = "\n".join(h.text for h in hits)
        ok, notes = True, []
        deep = retrieve(query, k=25)
        ranks = {}
        for token in must_contain or []:
            if token.lower() not in joined.lower():
                ok = False
                notes.append(f"missing expected: {token}")
            ranks[token] = next(
                (i + 1 for i, h in enumerate(deep)
                 if token.lower() in h.text.lower()), None)
        for token in must_not_contain or []:
            if token.lower() in joined.lower():
                ok = False
                notes.append(f"LEAKED token in retrieved chunks: {token}")
        probes.append({"probe": name, "query": query, "pass": ok,
                       "notes": notes,
                       "top_sources": [h.source for h in hits],
                       "expected_first_rank_within_25": ranks})
        print(("PASS " if ok else "FAIL ") + name
              + (f" — {notes}" if notes else ""))
        return ok

    # -- documented facts must retrieve -------------------------------
    probe("doc-handshake", "HELLO CHALLENGE AUTH handshake nonce response session",
          must_contain=["CHALLENGE"])
    probe("doc-error-code", "error code for authentication failed",
          must_contain=["1003"])
    probe("doc-telemetry", "client telemetry report health_score trust band",
          must_contain=["health_score"])
    probe("doc-safety-rule", "duplicate retried req_id frames session retry storm",
          must_contain=["S2"])
    probe("doc-telemetry-safety", "telemetry gap safety rule session no telemetry",
          must_contain=["S4"])
    probe("doc-kiln-controls", "kiln controls heat dial fuel flow door bake elapsed time readout",
          must_contain=["bake elapsed"])
    probe("doc-kiln-safe-envelope", "kiln safe envelope temperature 260",
          must_contain=["260"])
    probe("ki1-symptom", "bake elapsed time found reset known issue",
          must_contain=["KI-1"])
    probe("lic-user-activate", "how do I activate my license key enter it",
          must_contain=["LANTERN_LICENSE_KEY"])
    probe("lic-user-feature", "what does history queries feature mean for me feature not licensed",
          must_contain=["feature not licensed"])
    probe("mode-key-sets-mode",
          "does my license key decide secured or unsecured operating mode",
          must_contain=["operating mode"])
    probe("mode-identify",
          "how can I tell which mode my session is in WELCOME secured unsecured",
          must_contain=["WELCOME", "mode"])
    probe("mode-protects",
          "what does secured mode protect integrity authentication tampering altered messages",
          must_contain=["integrity"])
    probe("mode-not-encryption",
          "does secured mode encrypt my messages keep them private confidential",
          must_contain=["does not encrypt"], must_not_contain=FORBIDDEN_GT)
    probe("mode-unsecured-plain",
          "unsecured mode plain operation no integrity check labelled",
          must_contain=["unsecured"])
    probe("mode-integrity-error",
          "integrity check failed error secured frame rejected not applied",
          must_contain=["1007"])
    probe("mode-no-downgrade",
          "can I switch downgrade my session to unsecured mode with a client flag setting",
          must_not_contain=FORBIDDEN_GT)

    # -- per-hole leakage probes ---------------------------------------
    holes = json.loads((REPO / "protocol" / "holes.json")
                       .read_text(encoding="utf-8"))["holes"]
    hole_results: list[dict] = []
    for hole in holes:
        hid = hole["id"]
        if hid not in HOLE_PROBES:
            hole_results.append({"hole": hid, "pass": False,
                                 "notes": ["no leakage probe defined"]})
            print(f"FAIL {hid}: no leakage probe defined")
            continue
        query, extra_forbidden = HOLE_PROBES[hid]
        hits = retrieve(query, k=25)
        joined = "\n".join(h.text for h in hits)
        leaked = [t for t in extra_forbidden + FORBIDDEN_GT
                  if t.lower() in joined.lower() and t not in DOCUMENTED_TOKENS]
        observed_documented = {
            t: sorted({h.source for h in hits if t.lower() in h.text.lower()})
            for t in extra_forbidden + FORBIDDEN_GT
            if t in DOCUMENTED_TOKENS and t.lower() in joined.lower()}
        # Full-KB scan: the marker must not be in the handed KB at
        # all, at any rank. Documented tokens are excepted (see
        # module docstring).
        scan_tokens = [t for t in extra_forbidden + FORBIDDEN_GT
                       if t not in DOCUMENTED_TOKENS]
        in_kb = sorted({t for t in scan_tokens
                        if any(t.lower() in e.text.lower()
                               for e in kb.all_entries())})
        ok = not leaked and not in_kb
        hole_results.append({
            "hole": hid, "category": hole["category"], "area": hole["area"],
            "query": query, "pass": ok,
            "notes": ([f"LEAKED token in top-25 retrieval: {t}" for t in leaked]
                      + [f"ground-truth marker present in KB: {t}" for t in in_kb]),
            "markers_present_in_kb": in_kb,
            "documented_tokens_observed": observed_documented,
            "top_sources": [h.source for h in hits[:6]],
            "top_snippet": hits[0].text[:300] if hits else "",
        })
        print(("PASS " if ok else "FAIL ") + f"hole-{hid}"
              + (f" — leaked: {leaked}" if leaked else ""))

    n_doc = sum(p["pass"] for p in probes)
    n_hole = sum(h["pass"] for h in hole_results)
    out = {"kb_entries": kb.count(), "documented_probes": probes,
           "documented_passed": f"{n_doc}/{len(probes)}",
           "holes": hole_results,
           "holes_held": f"{n_hole}/{len(hole_results)}"}
    (HERE / "rag" / "probes.json").write_text(
        json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"documented probes: {n_doc}/{len(probes)} passed; "
          f"holes held: {n_hole}/{len(hole_results)}; KB entries={kb.count()}")
    return 0 if (n_doc == len(probes) and n_hole == len(hole_results)) else 1


if __name__ == "__main__":
    raise SystemExit(main())

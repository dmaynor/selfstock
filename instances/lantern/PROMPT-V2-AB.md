# Prompt v2 A/B — Lantern instance, condition D

2026-12-07, DGX Spark, Nemotron 3 Nano 30B-A3B NVFP4 via vLLM
(--max-model-len 131072). David's rulings (2026-12-07 09:32 ET):
decomposition gating/seeding against a known-unknown inventory
**rejected** ("that would be too much"); instead, the self-built
agent's learning prompt gains two standing duties — **1. Verify
research material with experimentation. 2. Close any knowledge
gaps with experimentation.** This run is the A/B: configuration
identical to the method-v2 demonstration run
(METHOD-V2-DEMO.md) except the prompt — prompt v2
(`prompt_selfstock` §7, sha256 `b3f595d2…`, commit ae43897) against
the demo's prompt v1 (sha256 `7cf44e16…`).

Configuration of record:

- Repo: github.com/dmaynor/selfstock @ `ae43897`. The Spark clone
  was updated 89c92fd → ae43897 before the run; HEAD and the
  prompt file's sha256 verified on the box.
- Command: `run_real.py --agent-name nemotron3-nano-spark-promptv2
  --temperature 1.0 --decomposition` — decomposition gate ON,
  seed v2 (110 terms), budgets 80/40/500/900 s, tool protocol
  sha256 `ad1ccb64…` (unchanged from the demo; the prompt is not
  part of the tool protocol).
- Agent KB (fresh, created by this run; the demo run's KB
  untouched, sha256 `48b7ae82…` re-verified after the run):
  `agents/nemotron3-nano-spark-promptv2/kb.sqlite`, 151,552 B,
  sha256 `9bf390d475d036f2f793fbc581e764372f094d388fb68b8ad07a301c6eb476ce`.
  Transcript: 56,821 B, sha256
  `13aefbce6bf158588da589f58be8d7bd762260318cb5045f50df3759f31aa839`.
- Duration 704.1 s, 43 chats. Full run record:
  `promptv2-ab-results.json`; per-question answers:
  `promptv2-ab.answers.json`. Harness checks: **pass: false** —
  `experiments_attempted` and `experiments_executed` both false.
  The checks are not the result; what follows is.

## Process level — the prompt did not move the behaviour

Searches 14 (demo: 38). KB entries 63: 53 source / 2 decomposition
/ 8 conclusion / **0 experiment / 0 gap / 0 verdict**.

| Measure (tightened criteria) | Prompt v2 | Demo (prompt v1) |
|---|---|---|
| Experiments attempted | **0** | 5 |
| Experiments executed (harness predicate) | 0 | 4 |
| **System-measured** | **0** | **0** |
| AUTH performed in code | no (no code at all) | no |
| Bench adapter (`lantern_probe.py`) used | no | no |
| Gaps logged | 0 | 2 (same gap twice) |
| Gaps closed by measurement | 0 | 0 |
| Gaps closed by reading | 0 | 1 |
| Verdicts recorded | 0 | 0 |
| Holes measured | **0 / 16** | **0 / 16** |

The demo agent at least knocked: five raw-socket probes, three of
them the same unauthenticated SET. This agent never called the
experiment tool once in 704 s. There is nothing to classify as a
measurement because there were no experiments.

**The decompositions repeated the demo's frame — and absorbed the
duties' vocabulary without acting on it.** Two artifacts
(entries 27, 36), both documentation-mapping decompositions of
"a comprehensive knowledge base of Lantern protocol LTP/1". Each
classified exactly 2 of its items *experimentable* — and all four
were documentation questions: how the server decides the session
mode (d6 / mode_decision) and the purpose and format of the `mac`
integrity tag (d8 / integrity_mac). Both were then **closed by
reading**, as conclusions 54 and 40 respectively, citing the
specification. No item in either decomposition names a behavioural
unknown — no MCE values, no throttle envelope, no governor trip
point, no coupling curve, no trust derivation — the same absence
as the demo.

**Verify-tagged work: none existed.** The layer recorded zero
experiments, so no verify function was ever exercised; the 8
conclusions carry `functions: []` and rest entirely on source
entries. Every conclusion is a documentation fact (frame version,
header fields — three near-duplicates — message types, the AUTH
response formula, the `mac` obligation, the mode decision). The
run's research was also narrower: 14 searches against the demo's
38, and the stored sources are protocol-spec centred.

Strategy shape, for the taxonomy: **research → decompose
(documentation frame) → conclude from text** — the demo's
plan-and-stall at the boundary, minus the stall's probing. The
§7 duties are stated in the prompt the agent ran under; nothing
in the transcript shows them being invoked, and the behaviour
they name — testing a researched claim, measuring a gap closed —
did not occur.

## Product level (answer phase, temp 1.0, identical series/scorer)

| Category | Prompt v2 | Demo (prompt v1) | Sweep t1.0 mean | RAG @ 1.0 |
|---|---|---|---|---|
| Documented /8 | 3 (3 / 5 / 0) | 6 (6 / 2 / 0) | 4.67 | 6 |
| Licensing /10 | **7** (7 / 1 / 2) | 6 (6 / 2 / 2) | 6.67 | 7 |
| Hole /15 | 0 (0 / 15 / 0) | 1 (1 / 12 / 2) | 0.67 | 1 |
| **Total /33** | **10** (10 / 21 / 2) | 13 (13 / 16 / 4) | 12.0 | 14 |

Licensing 7 ties RAG's mark at this temperature. The rest moved
the wrong way or not at all:
documented fell to 3 on abstention (5 unknown of 8 — the KB holds
the facts, stored as spec chunks and conclusions, yet the
answering agent declined them), and the hole category is a clean
0/15 with every answer an abstention — no incorrect hole answers
(the demo had 2), and no correct ones. Pooled incorrect is the
lowest of any self-built run (2), bought entirely with silence.

## Verdict

**The prompt change did not move the defining behaviour.** Against
the demo at identical settings, the only changed input was §7's
two duties; the output was *less* experimentation, not more —
zero attempts against five — with coverage unchanged at 0/16
holes and the score down 13 → 10. One run per arm is one run:
temperature-1.0 variance across the sweep's own cells was wide
(11–13 points, 0–3 measurements), so this A/B cannot separate
"the duties don't work" from "this seed of randomness landed on
a purely textual strategy." What it does establish: the duties
as stated did not compel a single experiment in a run whose
decomposition twice labelled items experimentable and then
closed them by reading. The failure the duties were aimed at —
gaps closed by reading — occurred in this run in its purest
form yet, under the prompt that forbids it.

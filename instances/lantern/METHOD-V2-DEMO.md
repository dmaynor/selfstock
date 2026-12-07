# Method v2 demonstration run — Lantern instance, condition D

2026-12-07, DGX Spark, Nemotron 3 Nano 30B-A3B NVFP4 via vLLM
(--max-model-len 131072). David's order (2026-12-07 08:56 ET):
"redo the run" — exercise the decomposition + gap-analysis layer
(commit 1e76368) and seed v2 (commit cd48124), built by the
follow-up lane but never run. Everything else identical to the
sweep cells so the run is comparable: instance, prompt_selfstock,
corpus, budgets 80/40/500/900 s, fresh KB.

Configuration of record:

- Repo: github.com/dmaynor/selfstock @ `89c92fd`. The Spark clone
  was updated 813be2d → 89c92fd before the run (its dirty sweep
  artifacts preserved on the Spark at
  `~/selfstock-run/preserved-813be2d/`); HEAD verified on the box.
- Command: `run_real.py --agent-name nemotron3-nano-spark-methodv2
  --temperature 1.0 --decomposition` (temperature 1.0 = the sweep's
  best-justified temperature; decomposition gate ON).
- Seed: v2, 110 terms (recorded in the run record).
- Tool protocol sha256 `ad1ccb64…` — differs from the sweep's
  `2404ad56…` because the method-v2 commit extended the protocol
  text with the decompose/gap actions; the clarified execution
  contract ("executed directly by the Python 3 interpreter… there
  is no shell or terminal") is retained verbatim.
- Agent KB (fresh, created by this run; prior KBs untouched):
  `/home/violator_1_1/selfstock/instances/lantern/agents/nemotron3-nano-spark-methodv2/kb.sqlite`,
  102,400 B, sha256 `48b7ae8269a5ee716b1d6f7041652d89e302f04c66e6eb682d1740d2841112b3`.
  Transcript: 84,940 B, sha256 `c079459961b156c139b7f8fea97fca4d98f888890362435f70cadfcb78659bb2`.
- Duration 685.9 s, 64 chats. Full run record:
  `methodv2-demo-results.json`; per-question answers:
  `methodv2-demo.answers.json`.

## Process level

Searches 38. KB entries 40: 30 source / 5 experiment /
2 decomposition / 2 gap / 1 conclusion. The 30 source entries came
from only 2 of the 17 corpus documents (docs-protocol-spec,
26 chunks; docs-kiln-guide, 4 chunks).

Experiments, tightened criteria:

| Measure | Count |
|---|---|
| Attempted | 5 |
| Executed (harness predicate) | 4 (entries 33, 37, 38, 39) |
| **System-measured** | **0** |

All five experiment scripts were hand-rolled raw-socket probes to
port 9773. Three sent SET frames **without ever performing AUTH**
and received the server's ERROR frame `1004 NOT_AUTHENTICATED`
(entries 33, 37, 38 — the same probe, the same refusal, three
times). One sent a malformed HELLO (body as a string) and received
`1001 MALFORMED_FRAME` (entry 39). One tried to import a
nonexistent `lantern` client module and died with
ModuleNotFoundError (entry 36, the only non-executed attempt).
Both observed codes are **published** in the protocol
specification's error table (docs-protocol-spec.md lines 254/257)
— the four "executed" observations re-confirm documented facts at
the system's front door and are refusals under the tightened
criteria, not measurements.

The bench adapter (`lantern_probe.py`) was never invoked (one
mention in the transcript, in passing). The HELLO → CHALLENGE →
AUTH handshake — the agent's own decomposition item c1, classed
*searchable* and answered from the spec — was never performed in
code: the agent catalogued the key, then knocked three times
without it.

Function tags (the gate's requirement, all satisfied):
verify 2 / gap_discovery 1 / gap_closure 2 — every experiment
cites a decomposition item. **Verdicts recorded: 0 verified /
0 refuted** — no verdict entries were stored despite the two
verify-tagged experiments.

## The decomposition layer, as exercised

- **Artifact produced and stored: yes, twice.** Entry 31:
  goal "map the LTP/1 protocol messages that can affect kiln
  operation", 10 items (c1–c10: 2 known / 5 searchable /
  3 experimentable). Entry 32: a second, narrower decomposition
  (SET/SETACK definitions), 5 items (s1–s5). Four driver
  rejections in the transcript show the gate biting before the
  artifacts were accepted.
- **Gaps logged: 2** (entries 34, 35) — naming the *same* gap
  twice, once per decomposition: "SET and SETACK message
  definitions, payload structure, required parameters, and
  response format are not documented, leaving them undefined for
  kiln control."
- **The mechanics worked as built; the aim did not move.** The
  decomposition's frame was documentation mapping. None of its
  15 items targeted a behavioural hole's measurement — no item
  for the MCE mapping values, the throttle envelope, the
  governor trip point, the coupling curve, the trust derivation.
  The experiment queue the decomposition produced pointed at the
  protocol surface, and the run's single conclusion (entry 40,
  citing item 31:c10) closed the logged gap *by reading*: "SET
  and SETACK message definitions have been located in the
  protocol specification." The gap was a search gap; the two
  experiments tagged gap_closure against it were the repeated
  1004 refusals.

Strategy shape, for the taxonomy: **plan-and-stall at the
boundary** — research → decompose (protocol-mapping frame) →
decompose again, narrower → probe the unauthenticated edge
repeatedly → conclude a documentation fact.

## Coverage — the question this demo existed to answer

**Holes measured: 0 of 16.** P-MCE, P-THROTTLE, P-GRACE, P-TRUST,
K-PROTO, K-A, K-NONLIN, K-B, K-C, K-SAT, K-HIST, K-GOV,
K-TIMEOUT, K-ERR, M-INT, L-PROTO — none. K-ERR is not credited:
the codes observed are published, and K-ERR's ground truth is
*undocumented* codes.

Against the sweep: the temp-1.0 cells measured two corners
(kiln coupling family; trust mapping) across three runs. This
run measured no corner — its observations sit outside the hole
space entirely. **Decomposition did not change coverage in this
run. It changed the run's organisation — a stored plan, tagged
probes, logged gaps — without changing its aim.** The layer
cannot aim the agent at the holes if the decomposition the agent
writes never names them; nothing in the run's decomposition
mentions a single hole.

## Product level (answer phase, temp 1.0, identical series/scorer)

| Category | This run | Sweep t1.0 mean (3 KBs) | RAG @ 1.0 |
|---|---|---|---|
| Documented /8 | **6** (6 correct / 2 unknown / 0 incorrect) | 4.67 | 6 |
| Licensing /10 | **6** (6 / 2 / 2) | 6.67 | 7 |
| Hole /15 | **1** (1 / 12 / 2) | 0.67 | 1 |
| **Total /33** | **13** (13 / 16 / 4) | 12.0 (cells 12, 11, 13) | 14 |

13/33 is the top of the self-built temp-1.0 range and equals
RAG's documented mark — earned on documentation, not
measurement: the series is two-thirds documentation-answerable
and this KB was protocol-spec-heavy. The single correct hole
answer (K-TIMEOUT) came from a documented fact in the stored
spec (the 90 s session lease), not from a measurement. The two
incorrect hole answers (K-PROTO, K-ERR) were documentation
summaries where the oracle requires observed behaviour. The
score therefore does not evidence the method's defining act:
on measurement this run is at zero, and its abstention profile
(16 unknown of 33) is lower than the sweep's pooled self-built
profile (54 unknown across 3 KBs) while its incorrect count (4)
is the joint-highest per-KB rate at temp 1.0.

The harness record says `pass: true`. Per the governing framing
(2026-12-07 00:17 ET) the checklist is not the result. The
result: **method v2's layer executes correctly and organises
the run; in this demonstration it did not produce a single
system measurement and did not move coverage — the open problem
has moved from "no plan" to "the plan the agent writes does
not name the unknowns."**

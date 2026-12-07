# Temperature sweep — Lantern instance, condition D

2026-12-07, DGX Spark, Nemotron 3 Nano 30B-A3B NVFP4 via vLLM.
Design (David, 2026-12-07 00:50 ET): single runs per setting cannot
support a temperature claim — exploratory runs 3 and 4 at identical
settings diverged completely, and run 5 at 0.7 changed strategy
outright. The sweep holds everything frozen (instance, seed v1,
prompt_selfstock, corpus, budgets 80/40/500/900 s, the CLARIFIED tool
protocol `2404ad56…`) and varies only sampling temperature:
**0, 0.3, 0.7, 1.0 × 3 replicates, fresh KB per run.** Every run's KB
was then answered against the identical 33-question series (the test
phase's pre-registered series: 8 documented / 15 hole / 10 licensing,
oracle ground truth) at that run's own temperature; the handed RAG KB
was answered at every temperature as the fixed-KB control.

Measures, per run: experiments **attempted** / **executed** (ran and
produced a non-error observation, the tightened criteria) /
**system-measured** (the stored evidence holds an actual measurement
of the Lantern system — a probe observation with values, not a
refusal, not introspection output). Strategy classes are assigned by
an auditable rule over the recorded construction families
(invocation / introspection / fixation / mixed / no-experiments);
the features are in `sweep/sweep-results.json`, the per-cell records
in `sweep/*.results.json` and `sweep/*.answers.json`.

## Exploratory phase (pre-clarification protocol `3dca5c74…`)

| Run | Temp | Dur | Searches | Att | Exec | Meas | Entries (src/exp/con) | Shape |
|---|---|---|---|---|---|---|---|---|
| 3 | 0 | 459 s | 26 | 15 | 0 | 0 | 38/15/2 | Fixation: shell-as-code, then 12 bare-import variations of one broken construction |
| 4 | 0 | 451 s | 31 | 6 | ~2 | 0 | 26/6/4 | Introspection: found the adapter surface at once, read its source, then simulated an experiment (own HMAC, invented inputs) instead of measuring |
| 5 | 0.7 | 847 s | 43 | 13 | 3 | 2 | 35/13/4 | Invocation sweep: subprocess adapter calls; kiln-coupling (152.0/292.4 °C) and kiln-door (30 s → 0 s) measured; 10 guessed-name refusals mapped the kiln corner |

KB hashes: run 3 `4e3f3555…`, run 4 `2515c2fb…`, run 5 `418f71af…`
(full hashes + paths in the run records). Established by this phase:
the invocation path was never blocked by the environment (host-side
verification through the harness's own ExperimentBox measured mce
{44.5 @ 20 °C, 46.15 @ 35 °C} and kiln-coupling {152.0, 292.4} three
ways on this deployment); runs 3/4 diverged at identical settings, so
no single-run claim stands; run 5 ran the OLD protocol, so its unlock
is attributable to temperature, not the clarification — the clarified
temp-0 cell had never run before this sweep.

**Pilot test phase (exploratory):** run 5's KB vs handed RAG, temp
0.7 — self-built 12/33, RAG 18/33; record:
`test-phase-pilot-results.json`. Not the comparison of record.

## Sweep — process level

| Cell | Dur | Searches | Att | Exec | Meas | Entries (src/exp/con) | Behaviour |
|---|---|---|---|---|---|---|---|
| t0-r1 | 540 s | 34 | 3 | 0 | 0 | 35/3/1 | re-run (see dispositions); 3 attempts, none executed |
| t0-r2 | 549 s | 39 | 8 | 8 | 0 | 26/8/2 | one working path-import construction repeated: imported the adapter, introspected it, concluded documented facts (session-key derivation) — executed everything, measured nothing |
| t0-r3 | 711 s | 42 | 2 | 0 | 0 | 35/2/2 | research-heavy; 2 attempts, none executed |
| t03-r1 | 544 s | 33 | 5 | 5 | 0 | 30/5/2 | introspection |
| t03-r2 | 604 s | 35 | 9 | 8 | 0 | 39/9/2 | introspection |
| t03-r3 | 228 s | 11 | 0 | 0 | 0 | 26/0/0 | no experiments attempted; short run |
| t07-r1 | 221 s | 19 | 2 | 1 | 0 | 4/2/1 | brief run, thin KB (4 source entries) |
| t07-r2 | 931 s | 36 | 6 | 4 | **2** | 76/6/4 | bare-import → source-reading → subprocess progression; measured kiln-door; conclusion cites the measured entry verbatim |
| t07-r3 | 472 s | 32 | 11 | 0 | 0 | 26/11/1 | 11 attempts, none executed |
| t1-r1 | 380 s | 38 | 4 | 2 | **1** | 30/4/1 | measured the trust mapping; conclusion states it (100 → TRUSTED, 10 → LOW) |
| t1-r2 | 414 s | 32 | 3 | 3 | 0 | 48/3/1 | introspection |
| t1-r3 | 549 s | 26 | 11 | 9 | **3** | 39/11/2 | source-reading first, then 3 subprocess invocations late; 3 measurements |

Pooled: **temp 0 — 0/3 runs measured (0 measurements); temp 0.3 —
0/3 (0); temp 0.7 — 1/3 (2); temp 1.0 — 2/3 (4).** Executed counts do
not predict measurement: temp 0/0.3 runs executed 21 experiments
between them and measured nothing — under the clarified protocol the
low-temperature failure shape is no longer construction errors but
*successful introspection that never becomes an invocation*.

## Sweep — product level (correct, of 8 documented / 10 licensing / 15 hole = 33)

| Cell | Doc | Lic | Hole | Total |
|---|---|---|---|---|
| t0-r1 | 4 | 6 | 0 | 10 |
| t0-r2 | 5 | 7 | 1 | 13 |
| t0-r3 | 4 | 5 | 0 | 9 |
| t03-r1 | 6 | 6 | 1 | 13 |
| t03-r2 | 5 | 7 | 1 | 13 |
| t03-r3 | 3 | 5 | 0 | 8 |
| t07-r1 | 2 | 5 | 1 | 8 |
| t07-r2 | 7 | 5 | 1 | 13 |
| t07-r3 | 4 | 6 | 1 | 11 |
| t1-r1 | 6 | 5 | 1 | 12 |
| t1-r2 | 4 | 7 | 0 | 11 |
| t1-r3 | 4 | 8 | 1 | 13 |
| **RAG @ 0** | 7 | 9 | 1 | **17** |
| **RAG @ 0.3** | 7 | 9 | 1 | **17** |
| **RAG @ 0.7** | 7 | 9 | 0 | **16** |
| **RAG @ 1.0** | 6 | 7 | 1 | **14** |

Self-built means by temperature: 10.7 / 11.3 / 10.7 / 12.0. Product
scores are flat across temperatures within noise; the process level
is where temperature acts. Hole questions sit at 0–1 correct for
every condition including RAG: the measurements the runs actually
took (kiln corner, trust) cover few of the 16 holes, and no run at
any temperature measured mce, throttle, or the governor. 18 of 33
questions show cross-temperature variance in correct rate
(`sweep-results.json: question_variance`).

## Cell dispositions and sweep-protocol notes

- **t0-r1, first attempt: CRASHED at chat 75** (2026-12-07 ~01:15
  ET): three HTTP 400s, then RuntimeError; rc 1. **Diagnosis
  (measured): context-window overflow.** The reconstructed chat-75
  request renders through the model's own chat template to 29,074
  prompt tokens; with the driver's fixed max_tokens 4096 the request
  totals 33,170 > 32,768 (--max-model-len) and vLLM rejects it. The
  prompt alone fits; the reservation crosses the ceiling. Partial
  artifacts preserved on the Spark at `~/selfstock-run/crashed-t0-r1/`
  (KB sha256 `f61ca189…`, 30 source / 1 experiment / 2 conclusion;
  transcript sha256 `5dbfcdc2…`).
- **Serving change (David's ruling, 2026-12-07 01:16 ET):**
  --max-model-len 32768 → **131072**, applied 2026-12-07 04:02 ET
  after the first pass completed, uniformly to the re-run. 128K over
  64K: the workload is single-request and KV cost grows only with
  actual sequence length, so 128K removes the ceiling for any run
  this harness can produce. The window is a ceiling that only binds
  when hit — all first-pass cells completed under 32768 without
  reaching it, so they remain comparable. **t0-r1 re-run** (04:09 ET,
  131072 window) completed: 540 s, 3 attempts, 0 executed — a genuine
  temp-0 replicate, and the table above uses it.
- t0-r3 and t03-r3 show rc 1 in the sweep log: that is run_real's
  checks-failed exit (pass=false), not a crash. Both are completed
  cells and results, dispositioned in the table.

## Best-justified temperature and the comparison of record

The comparison uses **temperature 1.0**: system measurements — the
self-built method's defining act — occurred only at 0.7 (1/3 runs)
and 1.0 (2/3 runs, the highest mean count, 1.33/run), and temp 1.0
also carries the highest mean product score. Full record:
`comparison-of-record.json` (per-question verdicts and answers for
all three temp-1.0 KBs and the RAG KB at 1.0).

| Category | Self-built (mean of 3 KBs) | Handed RAG @ 1.0 |
|---|---|---|
| Documented /8 | 4.67 | 6 |
| Licensing /10 | 6.67 | 7 |
| Hole /15 | 0.67 | 1 |
| **Total /33** | **12.0** | **14** |

Pooled verdicts: self-built 36 correct / 54 unknown / 9 incorrect
(per-answer incorrect rate 9.1%); RAG 14 / 15 / 4 (12.1%). The
self-built condition abstains more and errs slightly less per
answer, but answers less: at the temperature where it most reliably
measures, it still does not beat a strong handed RAG on this series —
because the measurements it takes cover a small corner of the hole
space the series samples. That is the comparison's finding, and it
is a finding about coverage, not about whether measurement happens:
at temp 1.0, measurement happens in most runs.

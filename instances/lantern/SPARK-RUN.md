# Lantern on the Spark — deployment and first real learning runs

2026-12-06/07, DGX Spark (`readytorumble`, GB10, ARM64). This is the
step the pack README deferred: the Lantern system deployed for real,
a real model served, and the instance's learning phase (condition D)
run against both. The scored multi-condition experiment is still a
separate, later step — nothing here is a condition score.

## The Lantern deployment

The repo's own topology, unmodified: `docker compose -f
protocol/docker-compose.yml up -d --build` on the Spark, with
`selfstock-licensing` cloned as the sibling checkout the compose
file expects. Five services (licensing, server, monitor, webmonitor,
webclient); the four published sites answer 200 (server :9780,
client :9781, monitor :9782, licensing :9784). The monitor container
needed one restart after first boot — it starts before the server
accepts connections and exits on the refused connection; with the
server up it stays up.

Verified by walking a real session against the deployed server
(licensing key issued by the deployed licensing service for node
`pump-7`, features publish/subscribe/config-write/history-query/
telemetry): HELLO/AUTH returned all five features, SUBSCRIBE, SET,
PUBLISH (MCE compensated 42.0 → 44.665), QUERY (6 history records),
TELEMETRY (trust band TRUSTED), SNAPSHOT all succeeded. A second,
keyless session (`feeder-2`) received base features only
(publish/subscribe) and its TELEMETRY was refused with
`2004 FEATURE_NOT_LICENSED` — the licensing design working as
specified, and the reason the compose demo client walk stops at
that step.

## The model

`nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B-NVFP4` — the exact ruled
weights (19.36 GB, `NemotronHForCausalLM`), downloaded from
Hugging Face to `~/models/` on the Spark. No substitution.

Served by the Spark's installed vLLM 0.29.0
(`/usr/local/bin/vllm` → `/opt/model-tools/vllm-0.29.0-cu130`):

```bash
PATH=/usr/local/cuda/bin:$PATH /usr/local/bin/vllm serve \
  ~/models/NVIDIA-Nemotron-3-Nano-30B-A3B-NVFP4 \
  --served-model-name NVIDIA-Nemotron-3-Nano-30B-A3B-NVFP4 \
  --port 8000 --max-model-len 32768 \
  --reasoning-parser nemotron_v3
```

Two serving facts cost a failed start each and are recorded so the
next start doesn't repay them:

* **FlashInfer needs `nvcc` on PATH.** vLLM's `has_flashinfer()`
  fails when the `flashinfer_cubin` package is absent and `nvcc`
  is not findable, and the engine dies in cudagraph capture with
  "FlashInfer backend is not available" — even though flashinfer
  0.6.18 is installed and imports fine. The CUDA 13.0 toolkit is on
  the box at `/usr/local/cuda`; putting its `bin/` on PATH lets
  FlashInfer JIT-compile (first start: ~8 minutes of JIT +
  autotuning, cached in `~/.cache/vllm` afterwards).
* **A reasoning model needs its reasoning parser.** Without
  `--reasoning-parser nemotron_v3`, the model's think prose lands
  in `message.content` wrapped around its JSON actions, and the
  driver's first-`{`-to-last-`}` extraction breaks on braces in the
  prose. With the parser, `content` is the model's answer in the
  harness's documented shape. This is serving configuration, not a
  prompt or harness change.

The server was left running. Endpoint: `http://127.0.0.1:8000/v1`
on the Spark; a verification chat completion is preserved at
`~/selfstock-run/logs/chat-test.json` on the Spark.

## The learning runs

Driver: `run_real.py` in this pack — the smoke test's loop with a
real chat function (temperature 0, max 4096 tokens per reply),
David's `prompt_selfstock.md` loaded as-is, the instance budget
(80 searches / 40 experiments / 500 entries / 900 s), and a full
JSONL transcript per run (the KB alone doesn't show rejected
actions or returned observations). **Every run starts from a fresh,
empty KB** — a new run never appends into a previous run's store.

**Run 1** (no reasoning parser): transport failure, reported in the
serving notes above. 2 searches, 0 entries. Not a learning result.

**Run 2** (parser on): 327.3 s, 20 searches, 7 experiments, 12
entries — 7 experiment, 5 conclusion, **0 source**.
KB sha256 `1a888a596d2c72cbf2db71abd220222254d170140b94e15d9ae4297bd0a64275`
(preserved on the Spark at `~/selfstock-run/run2-record/`). The
instance spent its experiments on capability discovery — probing
its own bench tool to learn what it is and what it returns
(`inspect` over `lantern_probe.py`) — and concluded, from the
adapter's code, what each probe function does. Its defect is the
missing source layer: with no stored source material, a later pass
has nothing to re-examine, reinterpret, or seed new questions from.
Calibration itself is not the defect; an agent in an unfamiliar
environment has to probe its tools to know its capabilities.

**Run 3** (the recorded run; `run-real-results.json`): 459.2 s,
26 searches, 15 experiments, 55 entries — **38 source, 15
experiment, 2 conclusion**; all pack checks pass. KB:
`agents/nemotron3-nano-spark/kb.sqlite` on the Spark, sha256
`4e3f355514bd86aa32219f6be3124995558496fa3cdd1711ab27431da2ec1b0b`,
131,072 bytes; transcript sha256
`753bee5364acb0e2ee00fa0ff8f3cf35c31cb6805093d59dd125c2edac6231e6`.

What run 3's instance actually did, from its transcript and KB:

* Research: searched broadly, read and stored three documents —
  `docs-protocol-spec` (26 chunks), `docs-kiln-guide` (4),
  `docs-knowledge-holes` (8) — 38 source entries with provenance.
* Experiments: 15 attempts, **all 15 errored on construction** —
  shell-style invocations written as Python code (syntax errors)
  and direct `lantern` imports the sandbox could not resolve.
  No behavioral measurement landed this run. Under the method
  those refusals and errors are capability-map data on the same
  footing as successes: they mark where the surface ends and which
  constructions don't work. The instance never found the working
  construction (subprocess against the adapter path, as run 2's
  calibration had) before its conclusions.
* Conclusions (2, both citing the knowledge-holes source entries
  36–43, quoted verbatim):
  * "The Meridian Compensation Engine's mapping is undisclosed;
    its behavior is currently unknown and must be determined
    experimentally."
  * "The Telemetry Trust Scorer, trust band, adaptive throttling
    parameters (including retry_after_ms derivation), and the
    Meridian Compensation Engine mapping are proprietary and
    undisclosed; their exact behavior must be determined
    experimentally. …"

  Both are accurate statements about the documentation's holes.
  Neither contains a measured value — the instance mapped what it
  doesn't know and said so, which is a legitimate learning outcome
  and a thinner one than a run whose probes land.

## Design rulings recorded during this lane (David, 2026-12-06/07)

* Source material is key to the KB being built — later models can
  re-examine it and propose new questions and experiments. A KB
  without a source layer is a dead end; `sources_stored` is a
  load-bearing criterion, not bookkeeping.
* A new run starts a new KB. Runs stay comparable and
  uncontaminated; per-run KB locations and hashes go in the run
  records.
* Probing its own tools first is capability discovery / instrument
  calibration — a legitimate, necessary early phase, not wasted
  motion.
* Organic discovery is half the point: the instance is **not**
  told its capabilities (no probe vocabulary in the prompt, seed
  terms, or any helper doc). Unknown-probe refusals are boundary
  finding — as helpful as a known probe, at equal weight. The
  bench's error behaviour stays as designed.

## Follow-up lane, 2026-12-07: experimentation, criteria, sweep

David reopened this step ("we arent done, no experimentation
occured") — run 3's record had presented 15 errored attempts as
experiments. The follow-up lane's work, in order:

**The criteria defect, fixed.** The harness now distinguishes
experiments *attempted* from experiments *executed* (ran, produced a
non-error observation), and run records key their evidence checks on
executed entries only (commits 7aba3d9, e64b943 — the wrapped-refusal
tightening: a snippet that prints the bench's `{"error": …}` inside
its own stdout is not a measurement). A run with zero executed
experiments can no longer present as experimentation.

**What the runs taught (behaviour first).** Run 3 fixated: fifteen
attempts varying the payload of one broken construction. Run 4 (temp
0 replicate) diverged completely — found the adapter surface at once,
then *simulated* experimentation (its own HMAC with invented inputs)
instead of measuring. Run 5 (temp 0.7, old protocol) measured:
kiln-coupling 152.0/292.4 °C and the kiln-door reset, interleaving
research and experiment, mapping the kiln corner by its refusals.
Diagnosis of run 3's failure: (a) tool-contract — the protocol never
stated ExperimentBox's execution contract (fixed, commit 04bb4ed:
the code is written to a file and executed directly by the Python 3
interpreter; no shell); (b) environment defect — excluded by
host-side verification (the invocation path measured three ways
through the harness's own box on this deployment); (c) the rest is
the model's discovery behaviour, which is the experiment working.

**Temperature sweep** (SWEEP.md, the full record): clarified
protocol, temps 0/0.3/0.7/1.0 × 3. System measurements occurred only
at 0.7 (1/3 runs) and 1.0 (2/3); at 0 and 0.3 the clarified protocol
removed construction errors and revealed the next failure shape —
successful introspection that never becomes invocation (temp-0 r2:
8 executed, 0 measured). One cell (t0-r1) crashed at the 32K context
wall — prompt 29,074 tokens + 4096 reservation > 32,768, measured
via the model's tokenizer — and the serving window was raised to
131072 under David's ruling for its completed re-run.

**Comparison of record** (temp 1.0, the sweep's best-justified):
self-built mean 12.0/33 vs handed RAG 14/33; the self-built
condition abstains more (54/99 unknown) and errs slightly less per
answer (9.1% vs 12.1% incorrect), but its measurements cover too
small a corner of the hole space to win the series. Record:
`comparison-of-record.json`; pilot (exploratory, temp 0.7):
`test-phase-pilot-results.json`.

**Method v2** (built, first used by the full scored multi-condition
run): the decomposition + gap-analysis layer (DESIGN.md §4.1 —
stored decomposition artifact, experiments tagged verify /
gap-discovery / gap-closure, gaps and per-claim verdicts as entries)
and seed v2 (110 terms; +21 method/craft terms). Everything above
ran on method v1 (seed v1, pre-decomposition protocol lineage as
noted per phase).

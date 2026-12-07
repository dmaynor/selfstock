# The Lantern instance pack

Everything one model instance needs to learn the **Lantern** system
(LTP/1) on its own, SelfStock-style — and the handed-KB baseline it
will be compared against. Lantern is a real system in this repo
(`protocol/`, `docs/`), not a generated domain: its documentation
is complete about contracts and deliberately incomplete about
behaviour (the 16 inventoried holes in `protocol/holes.json`).

| Piece | File |
|---|---|
| Instance definition | `instance.json` |
| Seed terms (terms only, no facts) | `seed_terms.md` |
| System prompt | `prompts/prompt_selfstock.md` — David's learning prompt, loaded as-is by `LLMDriver`; the instance does not get a rewritten prompt. Its sha256 is recorded in `instance.json`. |
| Corpus build | `build_corpus.py` → `corpus/` + `corpus-manifest.json` |
| Handed KB (condition C) | `build_rag.py` → `rag/handed-kb.sqlite`, `rag/manifest.json` |
| Retrieval probes | `probes_rag.py` → `rag/probes.json` |
| Experiment surface | `lantern_probe.py` → the real protocol system under `protocol/` |
| Smoke test (no model) | `smoke_test.py` → `smoke-results.json` |
| Real-model run | `run_real.py` → `run-real-results.json` + per-run transcript |
| Spark deployment + run record | `SPARK-RUN.md` |

## The fairness condition

Both knowledge conditions read the **same documentation set**: the
repo's `README.md` + `docs/` plus the live wiki, cloned fresh at
build time. The handed KB is encoded from exactly the files the
self-built instance can search — the corpus manifest records every
file's sha256 and both git HEADs (this repo's, and the wiki's).

Deliberate exclusions, recorded in the manifest: `docs/modes-plan.md`
(the internal implementation plan, not handed documentation) and
the separate `selfstock-licensing` repository (a different product's
internals; the user-facing `docs/licensing-user.md` is included).

## Build and verify

```bash
python3 instances/lantern/build_corpus.py   # clones the wiki fresh
python3 instances/lantern/build_rag.py      # condition C handed KB
python3 instances/lantern/probes_rag.py     # facts retrieve; holes hold
python3 instances/lantern/smoke_test.py     # learning loop, mock driver
```

`corpus/`, `agents/`, and the sqlite files are runtime artefacts
(gitignored); the scripts, manifests, probe results, and this pack
are the committed record, so the whole encoding is reproducible
from git.

## Probes

`probes_rag.py` runs two families: documented-fact probes (facts
the docs state outright must retrieve) and a leakage probe for
**every** hole in `protocol/holes.json` — the hole's ground-truth
markers must appear neither in deep retrieval (top 25) nor anywhere
in the handed KB. One recorded exception: `SSK-` is the documented
user-facing license-key *format* taught by the user guide itself,
so it is recorded when observed, not scored as a leak (the L-PROTO
hole — the licensing service protocol — has all its actual markers
absent from the KB entirely).

## The experiment surface

`lantern_probe.py` is the bench interface to the Lantern system:
each subcommand runs one small experiment against the in-process
system (kiln plant, server, client — the construction
`protocol/probe_holes.py` uses) and prints one JSON observation.
No probe reads implementation constants to report them; every
printed value was observed by operating the system.

## Known harness gaps this pack works around

* `cli.py learn` hardwires a generated domain's layout
  (`simulator.py`, ScriptedDriver probe semantics for synthetic
  entities). Lantern's experiment surface is a real system, not a
  simulator, so the pack drives the learning loop through the
  library API (`make_learning_context` + `LLMDriver`) — the same
  path the harness's tests use — with `lantern_probe.py` passed as
  the bench surface. The ScriptedDriver's synthetic probe templates
  do not map onto Lantern and are not used.
* The real-model run (an `LLMDriver` against an actual model) was
  deliberately **not** part of this pack's verification; it was the
  next step, taken once this pack was verified. It has since run —
  Nemotron 3 Nano 30B-A3B on the DGX Spark, via `run_real.py` —
  and is recorded in `SPARK-RUN.md`.

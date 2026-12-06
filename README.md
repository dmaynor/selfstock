# SelfStock

An agent harness where the agent **stocks its own knowledge base**.

Instead of handing the agent a pre-built retrieval corpus, SelfStock
gives it three things:

1. **A one-page seed of terms** for an area — names and vocabulary,
   never facts.
2. **Its own vector database** (sqlite, per agent).
3. **Search + experiment tools** — search over a source corpus, and a
   sandbox for running experiments against executable surfaces
   (e.g. a simulator).

…plus a budget and a meter. In a dedicated **learning phase**, before
it is tasked, the agent runs a loop —

```
research → hypothesise → experiment → conclude
```

— and stocks its knowledge base with three kinds of entries, each with
enforced provenance:

| Kind | What it is | Provenance |
|---|---|---|
| `source` | Retrieved material | Document id + query |
| `experiment` | What was run, what was observed | The run + the surface |
| `conclusion` | A statement drawn from evidence | Citations to evidence entry ids — **uncited conclusions are rejected by the store** |

Why bother? Because documentation is incomplete in graded ways
(DESIGN.md §6): facts stated outright **(a)**, mechanisms described
without their parameters **(b)**, and proprietary black boxes whose
behaviour is undisclosed **(c)**. Search repairs (a). Only experiment
repairs (b) and (c). Whether that repair is worth its cost — or whether
classic RAG is simply fine — is an empirical question, and this repo
ships the experiment that asks it, pre-registered readings included
(DESIGN.md §7).

## Install

```bash
pip install .            # stdlib-only runtime; Python ≥ 3.10
# optional: pip install .[dev]  for pytest (tests are unittest-style and
# also run with plain `python -m unittest`)
```

Embeddings sit behind a provider interface: an OpenAI embedding
provider is used automatically when `OPENAI_API_KEY` is set; otherwise
a deterministic local hashing embedder is used, so the full pipeline
runs and is testable with **no credentials at all**.

## Quickstart

```bash
# 1. Generate a synthetic held-out domain (fictional device, corpus,
#    simulator, seed page, hole inventory, questions)
selfstock generate ./domain

# 2. Run a learning phase: an agent stocks its own KB from the seed terms
selfstock learn ./domain ./agent-a

# 3. Task it — retrieval over its own KB only
selfstock ask ./agent-a "In overdrive mode, what is the effective seal pressure of the ...?"

# Use a real model instead of the credential-free scripted driver:
selfstock learn ./domain ./agent-a --driver llm   # needs OPENAI_API_KEY
```

## The comparison experiment

```bash
selfstock experiment ./run          # add --seed N to regenerate the domain
cat ./run/RESULTS.md
```

Six conditions, same domain/questions/driver/retrieval depth — and
**prompt parity**: every condition runs under its own system prompt,
written to best-practice standard *for that method* (`prompts/`,
DESIGN.md §8); each condition's prompt is recorded by sha256 in the
results. **A** no-KB control · **B** terms-only · **C** handed KB
(strong RAG: full corpus, paragraph-aligned chunking) · **D**
self-built KB (budgeted learning; its learning spend is metered and
counted) · **D-min** D's machinery under a minimal prompt (ablation) ·
**F** RAG + task-time experimentation — C's KB, plus probing the
simulator on the spot when retrieval fails; no learning phase.

Credential-free smoke run (scripted driver, hashing embeddings,
seed 1234; reproduced identically in structure on seed 777):

| Condition | Total | a_documented | b_partial | c_blackbox | KB entries |
|---|---|---|---|---|---|
| A no-KB | 0/39 | 0/26 | 0/8 | 0/5 | 0 |
| B terms-only | 0/39 | 0/26 | 0/8 | 0/5 | 0 |
| C handed RAG | 26/39 | 26/26 | 0/8 | 0/5 | 17 |
| D self-built | 39/39 | 26/26 | 8/8 | 5/5 | 71 (17 source, 27 experiment, 27 conclusion) |
| D-minimal | 39/39 | 26/26 | 8/8 | 5/5 | 71 (scripted driver ignores prompts; the ablation bites with a real model) |
| F RAG+experiment | 39/39 | 26/26 | 8/8 | 5/5 | 43 (17 handed + 13 experiment + 13 conclusion, grown at task time) |

D's learning cost for that run: 30 searches + 27 experiments, ~3 s.
F pays no learning cost but spends 13 task-time experiments and
~36.8k approx. retrieval tokens at task time, vs D's ~16.6k and C's
~34.7k. So even in the smoke run the interesting contest is D vs F:
same score, different *when* the cost is paid — before the task, or
during it.

Read these numbers the way DESIGN.md §7 pre-registers them: they show
the *pipeline* doing what it was designed to do under a scripted
driver — C structurally cannot answer (b)/(c) from documents that
omit the answers, and D's driver is built to probe for exactly those.
The open question — whether a *real model* left to its own judgement
builds a KB this well, and at what cost — is what the LLM-driver run
is for. If C ≥ D there, the pre-registered conclusion is "RAG is
fine", and that is a result, not a failure.

## Tests

```bash
PYTHONPATH=src python -m unittest discover -s tests
```

Cover: provenance enforcement (uncited/ghost-cited conclusions
rejected, experiments must record their run), every documented hole
being discoverable by experiment and absent verbatim from the corpus,
condition-A isolation (no KB ⇒ no retrieval ⇒ no answers), scoring,
and the end-to-end comparison run.

## Layout

```
src/selfstock/
  embeddings.py   provider interface + deterministic local fallback
  store.py        per-agent sqlite vector store, 3 entry kinds, provenance
  tools.py        corpus search + experiment sandbox
  learn.py        learning-phase facade: budget enforcement + meter
  drivers.py      scripted (credential-free) and LLM drivers
  task.py         task phase: retrieval over the agent's own KB
  domain.py       synthetic domain generator (corpus, simulator, holes)
  experiment.py   the 4-condition comparison experiment
  cli.py          generate / learn / ask / experiment
DESIGN.md         the method, the holes taxonomy, pre-registered readings
prompts/                  one system prompt per condition, all written to
                          best-practice standard for their method (prompt
                          parity, DESIGN.md §8): prompt_none, prompt_terms,
                          prompt_rag, prompt_rag_experiment, prompt_selfstock,
                          prompt_selfstock_minimal — each recorded by sha256
                          in the results of the condition that ran under it
```

## License

MIT — see LICENSE.

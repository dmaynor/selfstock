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

---

# The Lantern System

A working system that serves as SelfStock's second knowledge
domain: a stateful telemetry/control protocol, a controlled
physical plant, a safety monitor, licensing, and human control
sites — all documented in `docs/`, all runnable in Docker.

## Components

| Component | What it is |
|---|---|
| **Server** | LTP/1 protocol server (documented in `docs/protocol-spec.md`): handshake + challenge-response auth, subscriptions, publishing with routing, config, history queries, client telemetry, idempotent retries, session resume. Writes everything to the system database. |
| **Client** | Library + CLI (`protocol/lantern/client.py`). Also controls the kiln. |
| **Kiln** | A simulated kiln — the physical plant the system controls: heat dial, fuel flow, door, bakes with elapsed time, a live thermal simulation. Its human view is the **kiln site**. |
| **Safety monitor** | Watches the system **database** and flags unsafe behaviour under the rules in `docs/safety-rules.md` — it is never told about incidents; it concludes from DB evidence. CLI + monitor control site. |
| **Licensing** | Features are licensed per instance (user guide: `docs/licensing-user.md`). Keys also set each session's **operating mode** (below). The licensing service is a **separate product in its own repository** (`selfstock-licensing`, a sibling checkout); this system integrates with it as an external service. Without licensing configured, the server runs in **demo mode** with all features enabled. |

### Operating modes

Your license key sets your session's operating mode: **secured**
or **unsecured**. In secured mode, every message after sign-in
carries an integrity tag that each side checks — altered, forged,
or replayed messages are rejected and recorded. That is integrity
and authentication, **not encryption**: secured mode does not
encrypt your traffic, and anyone who can observe the connection
can still read it — use TLS or a private network for privacy. In
unsecured mode, messages are exchanged exactly as before, with no
per-message integrity check; it is plain operation, labelled
**UNSECURED** on every surface that shows the session. Demo
sessions (no licensing service) run unsecured and are labelled
**DEMO MODE**. Specification: `docs/protocol-spec.md` §3.1 · User
guide: `docs/licensing-user.md`.

## Control sites (all light/dark themed, toggle + OS default)

| Site | Local URL | What a human does there |
|---|---|---|
| Server control | http://localhost:9780/ | Status, sessions, configuration, terminate a session, clear history |
| Client control | http://localhost:9781/ | Connect, run commands, see responses, deliveries, telemetry counters |
| Monitor control | http://localhost:9782/ | Live safety view, flags with evidence, run a sweep, acknowledge/dismiss |
| Kiln site | http://localhost:9783/ | The kiln itself: temperature readout, bake elapsed time, control positions, operator controls |
| Licensing site | http://localhost:9784/ | (Separate repo) issue/view/manage keys and feature sets |

## Architecture and Docker topology

```bash
git clone <this repo> selfstock
git clone <licensing repo> selfstock-licensing   # sibling directory
docker compose -f selfstock/protocol/docker-compose.yml up
```

One compose stack, two user-defined bridge networks:

* **app** — client, server, monitor, web sites. The kiln service
  and kiln site run inside the server container.
* **licensing** — server + licensing service only. The server
  straddles both networks; clients and the kiln cannot reach the
  licensing service directly.

Services address each other **by service name** via Docker's
embedded DNS (e.g. the server reaches licensing as
`http://licensing:9784`); no container IPs, no localhost between
services. The system database is SQLite on a shared volume (schema:
`docs/database.md`). Service names/ports are environment-driven
with the compose service names as defaults.

**DGX readiness (future step, not yet done).** All images use the
official multi-arch `python:3.12-slim` base and stdlib-only code —
nothing x86-specific — so the stack is ready to build on ARM64
(DGX Spark / Grace). A later, separate step will bring the compose
stack up on a DGX, verify service-name DNS there, and run the demo
on it. That step has **not** been performed.

**No Docker handy?** The same topology runs as local processes:

```bash
PYTHONPATH=protocol python3 -m lantern.server --db lantern.db
PYTHONPATH=protocol python3 protocol/demo.py        # full end-to-end demo
sh protocol/verify_names.sh                          # name-addressing proof
```

The demo runs: normal sessions with telemetry → kiln operations
(bake, door, an overheat the dial alone doesn't explain) → a rogue
client (retry storm, out-of-scope settings) → the safety monitor
flagging all of it from DB evidence on its control site → licensing
gating (a feature OFF under one key, ON under another, then enabled
by a feature-set change) → operating modes (the same client
connecting under an unsecured key, then a secured key, then a
secured frame with a corrupted integrity tag, rejected and flagged
by the monitor).

## Known issues

See `docs/known-issues.md`. Current entry: **KI-1 — bake elapsed
time sometimes found reset** (open, under investigation).

## Documentation

`docs/protocol-spec.md` (the client<->server protocol, including
operating modes, §3.1) ·
`docs/client-guide.md` · `docs/monitor-guide.md` ·
`docs/kiln-guide.md` · `docs/database.md` ·
`docs/safety-rules.md` · `docs/licensing-user.md` (features and
operating modes) ·
`docs/known-issues.md` · `docs/knowledge-holes.md` (what the
documentation deliberately does not say, and why).

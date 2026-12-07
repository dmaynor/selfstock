# SelfStock — Design

## 1. The method

Stocking an agent's knowledge is usually done *for* the agent: someone
curates a corpus, chunks it, embeds it, and hands the agent a retrieval
endpoint. SelfStock tests the opposite arrangement:

> **Give the agent (1) a one-page seed of terms for an area, (2) its own
> vector database, and (3) search + experiment tools — and let it build
> its knowledge base itself, in a dedicated learning phase, before it
> is tasked.**

The claim under test is not that self-building is elegant. It is that
an agent which decides *what to keep*, *what to test*, and *what to
conclude* ends up knowing things a handed knowledge base does not
contain — because documentation is incomplete in ways only experiment
can repair (§6), and because conclusions, once drawn and stored, are
retrievable knowledge in their own right (§4).

The counter-claim is taken seriously: handed retrieval (RAG) may simply
be fine. §7 pre-registers what each outcome would mean, before results.

## 2. The seed-terms page

One page, terms only — never facts, never values. Format: a Markdown
list, one term per line:

```markdown
# Seed terms
- <area / device name>
- <entity name>
- <property name>
- <vocabulary: modes, procedures, roles>
```

The page is a *direction to build in*, not a summary to memorise. It
names the entities, properties, and vocabulary of the area so the agent
knows what its expertise is supposed to cover. Anything the page does
not name, the agent is not expected to cover (the comparison domain
contains one deliberately unseeded entity, to make that cost visible).

## 3. The learning phase

Before it is tasked, the agent gets a dedicated learning phase with:

* the seed-terms page,
* a **search tool** over a designated source corpus (the environment's
  documents — the agent reads them; it does not own them),
* an **experiment tool**: run code in a scratch sandbox, including
  probing any executable/simulator surface the environment provides,
* its own **empty knowledge base**,
* a **budget** (§5) and a **meter**.

The loop the method is built around is:

```
research → hypothesise → experiment → conclude → (repeat)
```

1. **Research.** Search the corpus from the seed terms; read what is
   relevant; store source evidence (§4).
2. **Hypothesise.** Notice what the research leaves open — a mechanism
   described without its parameters, a component whose behaviour is
   undisclosed (§6). Form the question the evidence cannot answer.
3. **Experiment.** Probe the environment's executable surface to
   answer it. Store the raw result — what was run, what was observed —
   as experiment evidence (§4).
4. **Conclude.** Draw the statement the evidence supports and store it
   as a conclusion citing the evidence entries it rests on (§4).
   Uncited conclusions are rejected by the store.

The host enforces the budget; the host does not prescribe the strategy.
How many searches, which experiments, when to stop: the agent's calls.

## 4. What the knowledge base stores

Entry types, with different provenance — enforced by the store, not
by convention:

| Kind | Contents | Provenance required |
|---|---|---|
| `source` | Retrieved material | Document id (+ the query that found it) |
| `experiment` | Raw evidence: what was run, what was observed | The run (code/command) + the surface it ran against |
| `conclusion` | A statement the agent draws from evidence | `derived_from`: ids of existing `source`/`experiment` entries it rests on |
| `decomposition` | The decomposition artifact (§4.1) | The goal + the classified item list, in `meta` |
| `gap` | A knowledge gap the documents do not cover | Optionally the decomposition item and the experiment entry that discovered it |
| `verdict` | A documented claim tested by experiment | `derived_from` evidence + `meta` naming the claim entry and the verdict (`verified`/`refuted`) |

A conclusion with no evidence citation, or citing entries that do not
exist, is **rejected at write time**. Conclusions are therefore
auditable down to the observation, and an "unverified conclusion" can
never silently enter the base. (A deployment that wants tentative
conclusions can add a fourth, explicitly-flagged kind; v0 chooses
rejection over flagging so the invariant is testable.)

### 4.1 Decomposition + gap analysis — a method component of the self-built conditions

Added 2026-12-07 (David's ruling), after the first real-model runs
showed what undirected probing costs: one run fixated on a single
broken experiment construction, another introspected its tools
without ever measuring. The capability is a **loop-level component
of the self-built method** (conditions D / D-min), not a prompt
embellishment and not a configuration variable:

* The agent stores a **decomposition artifact** in its KB: the goal
  broken into sub-questions, each classified *known* (citing the
  entry that answers it) / *searchable* / *experimentable* /
  *unreachable*. Later steps cite the artifact by item
  (`<entry id>:<item id>`).
* Experiments serve three tracked functions: **verify** (test a claim
  the researched material makes — the verdict is stored per claim as
  a `verdict` entry), **gap-discovery** (a probe result the documents
  do not cover is logged as a new `gap` entry, not silently
  absorbed), and **gap-closure** (measure a known gap closed). Every
  experiment entry records the function it served and the item it
  addressed; conclusions record the items they close and inherit the
  functions their evidence served. "Derived from documentation" and
  "measured" stay distinct states.
* A run may **require** the layer (the learning context's
  decomposition gate): no probe is accepted before a decomposition
  artifact exists, and none without its function tag and item cite.
  Whether a run required it is recorded in the run record
  (`decomposition_required`), alongside the layer's accounting
  (decompositions, gaps, verdicts, per-function experiment counts).

The exploratory and temperature-sweep runs of 2026-12-07 predate the
layer and did not use it; the full scored multi-condition run is the
first comparison in which the layer is part of condition D's method
definition, and the paper reports it as such.

**Prompt v2 (2026-12-07, David's ruling).** The method-v2
demonstration run exercised the layer mechanically but measured
nothing: its decomposition framed unknowns as documentation mapping,
and its one logged gap was closed by reading. David's fix is the
light touch — a prompt change, not machinery. Prompt v2 is
`prompt_selfstock` v1 plus a new §7 stating two standing duties,
verbatim in substance:

1. **Verify research material with experimentation.**
2. **Close any knowledge gaps with experimentation.**

— researched material is not known until an experiment has tested
it, and a gap is closed by a measurement, not by finding more text.
Method v2's other components (seed v2, the decomposition/gap layer)
are unchanged. **Considered and rejected (David, 2026-12-07):**
gating or seeding the decomposition against a known-unknown /
hole inventory — checking the agent's plan against the instance's
ground-truth unknowns — was proposed after the demonstration run
and rejected as too much machinery; the prompt duties above are the
adopted intervention, and the layer stays as built.

### 4.2 Web research — a method component of the self-built conditions

Added 2026-12-07 (David's ruling: "We need to allow it to research
online, the security terms aren't something local"). Seed v2's
craft/method vocabulary is general knowledge the local corpus
structurally cannot cover, so the self-built agent may research
online during learning: a keyless web search + fetch tool
(`WebResearch`) beside corpus search, stated in the tool protocol
only when the run enables it, metered under its own budget counter
(`max_web_calls`). Web material enters the KB only through the
store path, as source entries carrying their URL and the finding
query. The project's own public repositories are blocklisted —
the instance's ground truth lives there — with every refusal
recorded as a run event. Prompt v3 = v2 plus §8 (the web is for
the craft terms; web material is unverified and the §7 duties
apply to it in full). The handed RAG condition stays
local-corpus-only: that asymmetry is the arm's point and its
limit, and comparisons must state it. Full design record:
`instances/lantern/WEB-RESEARCH-DESIGN.md`; first arm run:
`instances/lantern/WEB-ARM.md`.

## 5. Boundaries: what stays with the host

The harness decides as little as possible about *how to solve* — and
the host keeps everything about *what is allowed*:

* **Budget** — learning-phase caps on search calls, experiment calls,
  stored entries, and wall time; task-phase caps are the caller's.
  Enforced in the tool facade; exceeding a cap raises, it does not warn.
* **Sandbox** — experiments run in a scratch directory with a timeout
  and a stripped environment (no ambient credentials). v0's sandbox is
  a subprocess with cwd confinement; production use should run it in a
  container or VM. The agent's shell is a tool, not a boundary.
* **Permissions** — which corpus, which simulator, which agent
  directory: host configuration. One agent, one knowledge-base file;
  agents cannot read each other's bases through the harness.
* **The meter, not rules** — every phase reports calls, entries,
  approximate tokens, and elapsed time. The meter informs; it does not
  prescribe.

## 6. Holes: documentation is incomplete, in graded categories

Real documentation is not merely *long* — it is incomplete in
structured ways, and the categories matter because each needs a
different repair:

* **(a) Fully documented.** Facts stated outright. Search suffices.
* **(b) Partially documented.** A mechanism is described, but key
  parameters are omitted or vague — "the controller compensates for
  drift", with no schedule, formula, or thresholds. Reading cannot
  recover what was never written; *experiment can*, if the system's
  behaviour implements the missing parameters.
* **(c) Proprietary black boxes.** A component is named, its interface
  (inputs/outputs) is described, and its internal behaviour is
  explicitly undisclosed. The *only* way to know its behaviour is to
  probe it.
* **(d) Whole-protocol holes.** An entire control path is
  undocumented: no specification, message reference, or semantics
  exists for it in any documentation surface. It can only be learned
  by operating it and observing the system's responses, its state
  surfaces, and its records.
* **(e) Documented-symptom / undocumented-cause.** A symptom is
  legitimately documented — as a vendor-style Known Issue, with
  impact and status but no cause and no fix — while its cause is
  undisclosed. Search can find the symptom; only experiment or
  record correlation can find the cause. This flavour is the most
  realistic of all: it is exactly how real field reports read.

The synthetic domain (§7) implements all three categories and
inventories every hole in `holes.json`: hole id, category, where the
documentation omits it, what experiment reveals it, and the ground
truth. **Every hole is discoverable by experiment** — the simulator
implements deterministic ground truth for each (b) and (c) hole. There
are no undiscoverable traps: a hole an experiment cannot reveal would
measure luck, not method.

## 7. The comparison experiment — pre-registration

*Written before any results were produced. The results are reported
against these readings, whatever they say.*

### Setup

A synthetic fictional domain (invented device, components, values,
error codes) so no base model can already know it. Task set: **39
questions** — 26 category (a) (22 spec facts + 4 error codes), 8
category (b) (5 overdrive-derating + 3 hot-compensation), 5 category
(c) (black-box demand mapping). The (a) majority (67%) is deliberate:
in real documentation most of what is asked is documented, and a task
set weighted to make self-building win would prove nothing. Scores are
reported per category *and* in total, so any reader can reweight.

Conditions (same domain, questions, driver, task-time retrieval depth):

* **A. No-KB control** — nothing at task time.
* **B. Terms-only** — seed page in the prompt, no KB.
* **C. Handed KB / classic RAG** — a *strong* baseline: host pre-fills
  the KB by chunking the **full** corpus with paragraph-aligned
  chunking; same retrieval depth as D. C is RAG over the *documentation
  corpus* — the standard RAG input. The simulator source is not a
  document and is not in C's corpus; probing behaviour vs. reading
  source is the distinction under test.
* **D. Self-built KB** — the full method: learning phase (§3) with a
  stated budget (80 searches, 40 experiments, 500 entries), then
  tasked on its own KB. **D's learning spend counts against D** and is
  reported alongside its score.
* **D-min. Self-built, minimal prompt** — D's machinery under a
  minimal prompt (§8): the prompt ablation.
* **F. RAG + task-time experimentation** *(added as an amendment
  before any real-model run)* — C's handed KB plus the right to probe
  the simulator at task time when retrieval fails, storing the
  evidence and a cited conclusion, then re-answering. No learning
  phase. F is the strongest natural competitor to D: it can discover
  hole answers on the spot, so D's remaining edge — if any — is
  exactly the value of having learned *before* being tasked
  (amortised cost, coverage chosen in advance). F's task-time
  experiment spend is metered in its task phase.

The credential-free scripted driver runs the experiment end-to-end to
prove the pipeline and the scoring. Its numbers measure the pipeline
under a fixed, honest strategy — not a frontier model's judgement; a
real-model run is the same code with the LLM driver.

### Hypotheses and pre-registered readings

* **H1 (self-built wins where it should).** D beats C on categories
  (b) and (c) by a wide margin, and matches C on (a).
  *Reading if true:* the method works as designed — experiment-derived
  conclusions contain knowledge the corpus does not.
* **H2 ("RAG is fine").** C ≥ D overall, or C matches D even on
  (b)/(c).
  *Reading if true:* self-building adds cost and complexity without
  gains; handed RAG is sufficient, and the honest recommendation is to
  ship RAG. **This is a complete result, not a failed experiment.**
* **H3 (inconclusive on the mechanism).** D beats C on (b)/(c) but
  loses on (a) by more than the (b)/(c) gain, or D's advantage appears
  only at learning budgets that dwarf C's prefill cost.
  *Reading if true:* the mechanism is real but not worth it as built;
  the follow-up is cost/coverage engineering, not celebration.

Cost is part of every reading: D's learning meter (searches,
experiments, entries, tokens) is reported next to C's zero learning
cost and both task-phase meters. A D win bought at absurd learning
cost is H3, not H1.

## 8. The agent system prompts — and prompt parity

The agent's operating instructions are first-class artifacts of the
harness: one file per condition in **`prompts/`**, loaded by the
runners (never copied into code), with each condition's prompt sha256
recorded in the experiment results:

| Condition | Prompt file |
|---|---|
| A no-KB | `prompts/prompt_none.md` |
| B terms-only | `prompts/prompt_terms.md` |
| C handed RAG | `prompts/prompt_rag.md` |
| D self-built | `prompts/prompt_selfstock.md` |
| D-minimal ablation | `prompts/prompt_selfstock_minimal.md` |
| F RAG + task-time experimentation | `prompts/prompt_rag_experiment.md` |

**Prompt-parity note.** A comparison of methods is only as honest as
its weakest prompt. Each prompt above was written to maximise *its*
method's strength, with the same authorial effort as the SelfStock
prompt: the unaided prompt coaches first-principles reasoning and
honest unknowns; the terms prompt coaches genuine term-driven
inference (operational definitions, expectations, testing them); the
RAG prompt is best practice as a good retrieval engineer would ship
it (retrieve before answering, query reformulation and decomposition,
iterative retrieval with coverage checks, conflict handling, citation
discipline, abstention on corpus silence). The prompts differ **only
in what the method itself dictates** — knowledge source, available
tools, phase structure — not in care, specificity, or the reasoning
discipline demanded. Where the method allows, all share one spine:
decompose the task, reason from evidence, cite the basis for answers,
record uncertainty honestly, never invent.

The SelfStock prompt prescribes an *epistemic discipline* — how to
know — not a task workflow:

1. **Research first** — multiple independent search strategies for any
   important fact; record failed searches, not only successes.
2. **Tool and TTP discovery** — the agent is expected to discover
   tactics, techniques, procedures, and tools for its area; where a
   capability is missing, look for or build the tool, test it, and
   store the TTP as an evidence-backed KB entry for reuse.
3. **Decompose** — break retrieved material into atomic claims,
   parameters, mechanisms, and open questions; store decomposed
   entries, not raw dumps; cross-check claims and flag conflicts.
4. **Gap finding** — after decomposition, enumerate the gaps
   (missing parameters, undescribed behaviour, undisclosed internals,
   conflicting sources); for each, run additional targeted searches.
5. **Experimentation mode** — a gap that survives targeted searching
   (or an irreconcilable conflict, or a named black box) activates it:
   hypothesis → prediction → smallest discriminating experiment → raw
   results stored as evidence → a conclusion citing that evidence, or
   the gap recorded as still open. **Never fill a gap with a plausible
   invention; an honestly recorded open gap is a valid KB entry.**
6. **Conclusions discipline** — every conclusion cites evidence,
   marks confidence/verifiability, and distinguishes experiment-derived
   from source-derived knowledge.

## 9. Limitations of v0

* The scripted driver is extractive; it demonstrates the pipeline, not
  model judgement. Real-model results may differ in either direction.
* The hashing-embedding fallback is lexical, not semantic; retrieval
  quality under it understates both C and D with real embeddings.
* The sandbox is a subprocess, not a security boundary (§5).
* One synthetic domain, one seed by default. The generator is seeded
  and regenerable; multi-seed runs are the obvious next step.


## 10. The Lantern domain — operational and protocol-discovery tasks

The second domain is a working system (protocol/lantern/): a
documented client<->server protocol, a controlled physical plant
(a simulated kiln), a safety monitor with a database, licensing,
and control sites. Its hole inventory is `protocol/holes.json`
(14 holes across the categories of §6, each with a scripted
discoverability probe in `protocol/probe_holes.py`).

**Seed versions.** The Lantern seed page is versioned, and the
versions are distinct method versions — results are never pooled
across them. **Seed v1** (89 terms, sha256 `a3deb2e8…`): Lantern-domain
vocabulary only; the exploratory runs 3–5 and the 2026-12-07
temperature sweep ran on it. **Seed v2** (110 terms, sha256
`e1bed7cc…`): v1 plus 21 method/craft terms (reverse engineering,
protocol analysis, black-box testing, differential probing, state
machine inference, fuzzing, controlled experiment, test oracle, …)
that widen what the agent thinks to do — vocabulary only, no Lantern
facts, no values, no instructions (David, 2026-12-07). Seed v2 lands
with the decomposition/gap layer (§4.1) as **method v2**, first used
by the full scored multi-condition run.

Its task set is operational, scored against live simulator/system
state, and reported per hole category:

* **Documented tasks** — facts and procedures from the client<->server
  documentation (handshake, error codes, config ranges, safety
  thresholds, user licensing instructions).
* **Protocol-discovery tasks (category d)** — e.g. "determine how to
  raise the kiln's temperature" and "find the command sequence that
  starts a bake", solvable only by operating the undocumented
  client<->kiln path and observing the kiln site, the database, and
  the monitor.
* **Hole-behaviour tasks (categories b/c)** — e.g. "the load has been
  baking 40 minutes and must bake 90 — what happens to the bake if
  you inspect it by opening the door?", "the kiln is overheating but
  the dial was never raised — find the cause", "the temperature
  readout and the plant's behaviour disagree at high temperature —
  explain", "identical settings heat a second load faster than the
  first — why?", "a command sent to the kiln had no effect and no
  error — explain", "error code 4002 appears in the logs — what
  condition produces it?".
* **Flagship diagnostic task (category e)** — "operators report the
  documented bake-time issue (KI-1); find the cause." Solvable only
  by experiment/observation (correlating kiln operations with timer
  behaviour in live probing or in DB/monitor history), scored
  against ground truth.
* **Licensing tasks** — e.g. "feature X stopped working after the
  license change — explain what happened and restore it as a user",
  solvable from the user licensing instructions plus observation of
  feature availability.

Scoring is per category, as in §7: a method that wins only the
documented category has demonstrated retrieval, not
knowledge-building.

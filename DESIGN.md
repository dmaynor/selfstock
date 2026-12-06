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

Three entry types, with different provenance — enforced by the store,
not by convention:

| Kind | Contents | Provenance required |
|---|---|---|
| `source` | Retrieved material | Document id (+ the query that found it) |
| `experiment` | Raw evidence: what was run, what was observed | The run (code/command) + the surface it ran against |
| `conclusion` | A statement the agent draws from evidence | `derived_from`: ids of existing `source`/`experiment` entries it rests on |

A conclusion with no evidence citation, or citing entries that do not
exist, is **rejected at write time**. Conclusions are therefore
auditable down to the observation, and an "unverified conclusion" can
never silently enter the base. (A deployment that wants tentative
conclusions can add a fourth, explicitly-flagged kind; v0 chooses
rejection over flagging so the invariant is testable.)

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

## 8. The agent system prompt

The agent's operating instructions are a first-class artifact of the
harness: **`prompts/agent_system.md`**, loaded by both the learning
and task phases (never copied into code), with its sha256 recorded in
every experiment run's results.

The prompt prescribes an *epistemic discipline* — how to know — not a
task workflow:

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

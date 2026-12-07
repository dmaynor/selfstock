# Web arm — Lantern instance, condition D + web research

2026-12-07, DGX Spark, Nemotron 3 Nano 30B-A3B NVFP4 via vLLM
(--max-model-len 131072). David's ruling (2026-12-07 09:37 ET):
"We need to allow it to research online, the security terms aren't
something local." The arm adds web research to the self-built
condition (design: WEB-RESEARCH-DESIGN.md) and runs the
configuration of the prompt-v2 A/B — decomposition required, seed
v2, temperature 1.0, fresh KB — with the web enabled. The prompt is
v3 (v2 + §8, sha256 `e7853671…`); the prompt difference from the
A/B is §8 alone, and the tool protocol differs by the web section
(sha256 `3998ce5a…`).

Configuration of record:

- Repo: github.com/dmaynor/selfstock @ `07c8c76`. The Spark clone
  was updated fd9c959 → 07c8c76 before the run; HEAD and the
  prompt file's sha256 verified on the box.
- Command: `run_real.py --agent-name nemotron3-nano-spark-web-arm
  --temperature 1.0 --decomposition --web --max-web-calls 60` —
  budgets 80 corpus searches / 40 experiments / 500 entries /
  900 s, plus the web budget: **max_web_calls 60** (search + fetch
  sharing one counter), chosen at the scale of the corpus-search
  budget — roughly three web calls per craft term on the seed
  page, generous headroom that still cannot let the web swallow
  the learning phase. The agent spent 2.
- Agent KB (fresh, created by this run; prior runs' KBs
  untouched): `agents/nemotron3-nano-spark-web-arm/kb.sqlite`,
  471,040 B, sha256 `6aaedf5a834f…`. Transcript: 36,528 B,
  sha256 `fa1c1f68…` (both re-verified byte-identical after
  transfer from the Spark). Duration 439.8 s, 30 chats — the
  agent called `done` with every budget nearly untouched.
  Full run record: `web-arm-results.json`; per-question answers:
  `web-arm.answers.json`.
- Harness checks: **pass: true** — and the checks are not the
  result. One check deserves a footnote on the record:
  `experiments_executed` rests on the harness predicate counting
  entry 33, whose entire observation is the agent's own caught
  exception printout (`ERROR: name '__file__' is not defined`,
  exit 0, non-JSON stdout). Under the tightened criteria this run
  executed **zero** experiments. The predicate counts any
  exit-0 non-JSON output as executed; the tightened criteria exist
  because of exactly this class.

## What the agent actually did

The run's research collapsed onto a single question. Its first
corpus search dumped the entire seed page — all 110 terms,
craft vocabulary included — into one query; every subsequent
search (12 corpus, 1 web) chased one topic: how the licensing
service's validation snapshot decides the session's feature set
and mode. Its single decomposition (entry 27) framed the goal as
"Explain the Lantern protocol handshake and authentication
mechanism" — four items, **all classed searchable, zero
experimentable**. The one gap it logged (entry 29) is the run's
best moment: the licensing snapshot/mode evaluation is a genuine
unknown, correctly spotted.

Against that gap it probed four times (one probe was
gate-rejected for citing a gap entry as a decomposition item):

| # | Construction | Outcome |
|---|---|---|
| exp_001 | real `LanternClient` HELLO, code emitted with literal `\n` escapes | SyntaxError |
| exp_002 | same client, real newlines | `ModuleNotFoundError: No module named 'lantern'` |
| exp_003 | read `lantern_probe.py` source and `exec` it in-process, no arguments | `ERROR: name '__file__' is not defined` |

No AUTH was performed (exp_002 would have attempted the
handshake through the real client library and died on the import
first). The bench adapter was never invoked as a probe — only
read as source. **System-measured: 0. Holes measured: 0 / 16.**
The gap was then closed by a conclusion (entry 32) resting on a
documentation conclusion and the failed exp_002 — closed by
reading, again.

## The web ledger

- **Web calls: 2 of 60** — one search, one fetch. Refusals: **0**
  (the blocklist was never triggered; the agent never reached for
  the project's repositories. Its discipline is proven by the unit
  tests, not by this agent).
- The single web search (chat 26, after all probing had failed)
  was for the *system*, not for any craft term: "Lantern licensing
  validation snapshot feature set secure mode" — vocabulary drawn
  from the local documentation, which does mention a validation
  snapshot. No seed craft term ever drove a web search; none drove
  a dedicated corpus search either.
- The search's first hit was `lantern.healthit.gov`'s "Lantern
  Validation Rules and Descriptions" — the U.S. HHS **Lantern**, a
  FHIR endpoint-monitoring project that shares nothing with this
  system but its name. The agent fetched it and stored it whole:
  **101 of the KB's 134 entries (75%) are chunks of that unrelated
  product's PDF** (60 KB of poorly-decoded text; "fhir" appears 17
  times in it). It is, by entry count, the largest single source
  in the knowledge base.
- The stored web material was **never used**: both conclusions
  predate the store, no verdict exists, and no entry cites a web
  entry. It was also never verified — no experiment touched any
  claim in it. The web store was the run's last research act;
  the agent then said done.

## Process level (tightened criteria)

| Measure | Web arm | Prompt-v2 A/B | Method-v2 demo |
|---|---|---|---|
| Corpus searches | 13 | 14 | 38 |
| Web searches / fetches | 1 / 1 | — | — |
| Experiments attempted (reached the box) | 3 | 0 | 5 |
| Experiments executed (tightened) | **0** | 0 | 0 |
| **System-measured** | **0** | **0** | **0** |
| AUTH performed in code | no | no | no |
| Bench adapter used as a probe | no | no | no |
| Decompositions / items experimentable | 1 / 0 | 2 / 4* | 2 / — |
| Gaps logged / closed by measurement | 1 / 0 | 0 / 0 | 2 / 0 |
| Verdicts recorded | 0 | 0 | 0 |
| Holes measured | **0 / 16** | **0 / 16** | **0 / 16** |
| KB entries | 134 (101 web) | 63 | ~90 |

\* the A/B's four "experimentable" items were documentation
questions, closed by reading.

## Product level (answer phase, temp 1.0, identical series/scorer)

| Category | Web arm | Prompt-v2 A/B | Demo | Sweep t1.0 mean | RAG @ 1.0 |
|---|---|---|---|---|---|
| Documented /8 | 4 (4/4/0) | 3 | 6 | 4.67 | 6 |
| Licensing /10 | 5 (5/1/4) | 7 | 6 | 6.67 | 7 |
| Hole /15 | 0 (0/14/1) | 0 | 1 | 0.67 | 1 |
| **Total /33** | **9** (9/19/5) | **10** | **13** | **12.0** | **14** |

Licensing incorrect (4) is the worst of any self-built run
(A/B 2, demo 2). One caution against a tidy story: the specific
wrong phrases in those answers ("licence-validation endpoint",
"demo-no-endpoint") do **not** appear in the stored web text, so
direct copying from the HHS document is not evidenced. What is
evidenced is dilution: at answer time, retrieval over this KB
draws on a base that is three-quarters unrelated same-named
material, and the licensing score fell while its error count
doubled. The one incorrect hole answer (P-MCE) explained that
the MCE's formula is undisclosed — a documentation summary
where the oracle requires observed behaviour, the standing
hole-category failure.

## Verdict

**Online research changed nothing the agent knows that it used,
and nothing it does.** Given the web for the craft terms, the
agent never researched a craft term — online or locally. It used
the web once, late, after its probing had failed, aimed at the
system question it was already stuck on; the open web answered
with a larger, unrelated product that happens to share the
system's name, and the agent imported that product's
documentation as three-quarters of its knowledge base without
citing, testing, or using a single entry of it. Coverage stayed
at 0/16 holes, measurement stayed at zero, and the score (9/33)
is the lowest of the three method-v2-era runs.

The capability itself is sound — the tool works, the contract is
stated, the blocklist held untriggered, the provenance is exact.
What this run measures is appetite: at temperature 1.0, this
model's research strategy is single-topic and text-bound, and a
new research surface gets used the way the old ones were — as
more reading, in service of the one question it had already
chosen. One run is one run (the sweep's own temp-1.0 cells
ranged 11–13 points and 0–3 measurements), and the arm stands
for the full multi-condition run, where the web is now part of
condition D's method definition.

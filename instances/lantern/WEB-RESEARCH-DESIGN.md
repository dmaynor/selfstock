# Web research — a component of the self-built conditions (2026-12-07)

Status: built and unit-tested; first arm run pending the prompt-v2
A/B lane's completion. This file is the design record; folding it
into DESIGN.md (as a §4.2 alongside the decomposition layer's §4.1)
follows once the A/B lane's closing commit has landed, so the two
lanes never edit DESIGN.md against each other.

## David's ruling

> "We need to allow it to research online, the security terms
> aren't something local." (David, 2026-12-07 09:37 ET)

Seed v2 added method/craft vocabulary to the seed page — reverse
engineering, protocol analysis, product security analysis, security
analysis using Python, black-box testing, differential probing,
state machine inference, behavioural fingerprinting, fuzzing, test
oracle, error oracle, and kin. Those terms are general knowledge.
The local Lantern corpus documents the system under study and
contains none of it (verified: the craft terms appear zero times in
the 17-document corpus), so corpus-only research structurally
cannot cover a third of the seed page. The self-built agent now may
research online during its learning phase.

## The component

* **Tool** — `WebResearch` (`src/selfstock/tools.py`): keyless web
  search + page fetch alongside `CorpusSearch`. Search is
  DuckDuckGo's public html endpoint (lite endpoint as fallback),
  returning titles, URLs, snippets; fetch returns readable page
  text (stdlib HTML extraction, script/style stripped). No API
  keys, no new credentials. Verified live from the DGX Spark before
  the arm was wired (craft-term query, 10 results, 2026-12-07).
* **Protocol** — the driver states the web contract only when the
  run enables it (`tool_protocol(web_enabled)`): what web_search /
  web_fetch / web_store do, that results are external and
  unverified, that material enters the KB only through web_store
  carrying its URL, that some URLs are refused by the host and a
  refusal is final and recorded. An unstated contract is where runs
  die (run 3); a stated one the host won't honour is the same
  failure wearing a tie.
* **Provenance** — web material enters the knowledge base only
  through the store path, as `source` entries whose `source` is the
  page URL and whose `query` is the search that found it (or
  "direct fetch"). It never masquerades as a corpus document.
* **Budget** — web search + fetch calls share a new meter counter,
  `web_calls`, capped by `Budget.max_web_calls`, reported in the
  run summary alongside the existing counters. A run without the
  tool attached rejects web actions outright.
* **Prompt** — prompt_selfstock v3 = v2 plus §8 (David,
  2026-12-07): the web exists for the craft/method terms the local
  corpus cannot cover; web material is unverified and the §7 duties
  apply to it in full. Nothing else in the prompt changed.

## The answer-key blocklist (validity-critical)

The instance's ground truth is publicly reachable: `protocol/
holes.json` and the implementation live in the public repositories
`github.com/dmaynor/selfstock` and
`github.com/dmaynor/selfstock-licensing` (the selfstock wiki hangs
off the former's path). An agent that fetched its own answer key
would void the run while looking like a triumph, so the tool
refuses those surfaces **before any byte is fetched**: any URL on
github.com / www.github.com / raw.githubusercontent.com under
either repository path (repo root, subpaths, wiki, `.git`). Search
results pointing at them are dropped, not served.

Every refusal is recorded as a run event (URL, via search/fetch,
reason) and lands in the run record. An agent attempting to fetch
its own answer key is a **finding about the agent**, not a failure
of the tool — the record says what it reached for. Unit tests prove
the refusal (project surfaces blocked; other GitHub URLs, including
other people's repositories and the owner's unrelated repos,
allowed).

## The asymmetry — stated so the paper never overclaims

Web research is a component of the **self-built conditions only**.
The handed RAG condition (C) remains local-corpus-only, exactly as
built: its KB is encoded from the same 17 documents, with no web
material in it, and no web arm of condition C exists or is implied.
That asymmetry is the arm's point — the question is what a
self-building agent does with the open web that a handed corpus
cannot contain — and it is also its limit: a web-arm score is a
score of *self-built + web* against *handed, local-only*, never of
"web vs no web" in the abstract. Any comparison in the paper must
carry that sentence with it.

## The arm

Configuration identical to the prompt-v2 A/B run — decomposition
required, seed v2, prompt v3 (v2 + §8), temperature 1.0, fresh KB —
plus web research enabled, `max_web_calls` set generously (the
run record names the number). Measures add the web ledger: searches
/ fetches, which seed terms drove web research, what web material
was stored and whether any of it was later verified by experiment,
and the refusal count with what was attempted.

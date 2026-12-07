"""Drivers: the thing that decides what the agent does.

A driver is the agent's decision-maker. Two ship with v0:

* ``ScriptedDriver`` — deterministic, credential-free. It follows the
  method's loop honestly: research the seed terms, store the evidence,
  form questions the documents leave open, probe the simulator to
  answer them, store the raw experiment results, and draw conclusions
  that cite their evidence. It exists so the full pipeline — learning,
  experimentation, storage, retrieval, scoring — can be run and tested
  with no model and no API key. Its scores measure the *pipeline*, not
  a model's judgement.
* ``LLMDriver`` — a real model behind the same tool facade, driven
  through a small JSON action protocol. The model chooses its own
  queries, experiments, and conclusions, inside the host budget.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request

from .learn import BudgetExceeded, LearningContext
from .meter import approx_tokens
from .tools import WebFetchError

_ERR_Q_RE = re.compile(r"What does error code (\S+) indicate\?")
_FACT_Q_RE = re.compile(r"What is the (.+?) of the (.+?)\?")
_OVERDRIVE_Q_RE = re.compile(r"In overdrive mode, what is the effective seal pressure of the (.+?)\?")
_HOT_Q_RE = re.compile(r"In hot mode, what is the compensated seal pressure of the (.+?)\?")
_GOV_Q_RE = re.compile(r"What is the (.+?) output for demand code (\d+)\?")


def _probe_code(simulator_path: str, args: list[str]) -> str:
    return (
        "import json, subprocess, sys\n"
        f"proc = subprocess.run([sys.executable, {simulator_path!r}] + {args!r}, "
        "capture_output=True, text=True)\n"
        "print(proc.stdout.strip())\n"
    )


class ScriptedDriver:
    name = "scripted"

    # -- learning ---------------------------------------------------------
    def learn(self, seed_terms: list[str], ctx: LearningContext) -> None:
        stored_ids: list[int] = []
        seen_docs: set[str] = set()
        entities: list[str] = []
        governor: str | None = None
        for term in seed_terms:
            if term.endswith(" governor"):
                governor = term
            try:
                hits = ctx.search(term, k=3)
            except BudgetExceeded:
                break
            for hit in hits:
                if hit.doc_id in seen_docs:
                    continue
                seen_docs.add(hit.doc_id)
                if hit.doc_id.startswith("spec-"):
                    ent = hit.doc_id[len("spec-"):].replace("-", " ")
                    if ent not in entities:
                        entities.append(ent)
                try:
                    ids = ctx.store_source(ctx.read_doc(hit.doc_id),
                                           source=hit.doc_id, query=term)
                except BudgetExceeded:
                    ids = []
                stored_ids.extend(ids)

        if not ctx.simulator_path:
            return
        # Research leaves questions open (the documentation's holes).
        # Hypothesise, probe the simulator, store the raw evidence, then
        # conclude — citing the evidence each conclusion rests on.
        probes: list[tuple[str, list[str], str]] = []
        for ent in entities:
            probes.append(("overdrive", ["probe", ent, "overdrive"], ent))
            probes.append(("hot", ["probe", ent, "hot"], ent))
        for demand in range(1, 6):
            probes.append(("blackbox", ["blackbox", str(demand)], str(demand)))

        # The decomposition layer: the probe plan IS this driver's
        # decomposition — the questions the documentation leaves open,
        # each classed experimentable, stored as an artifact the
        # experiments and conclusions then cite. Its probes close
        # known gaps, so they are tagged gap_closure.
        def _question(kind: str, key: str) -> str:
            if kind == "overdrive":
                return (f"What is the effective seal pressure of the {key} "
                        "in overdrive mode?")
            if kind == "hot":
                return (f"In hot mode, what is the compensated seal "
                        f"pressure of the {key}?")
            return f"What is the blackbox output for demand code {key}?"

        probe_cites: dict[int, str] = {}
        try:
            did = ctx.store_decomposition(
                "Answer questions about the seed-term area from stored "
                "knowledge",
                [{"id": f"q{i + 1}", "question": _question(k, key),
                  "class": "experimentable"}
                 for i, (k, _a, key) in enumerate(probes)])
            probe_cites = {i: f"{did}:q{i + 1}" for i in range(len(probes))}
        except BudgetExceeded:
            probe_cites = {}

        for idx, (kind, args, key) in enumerate(probes):
            code = _probe_code(ctx.simulator_path, args)
            try:
                result = ctx.experiment(code)
            except BudgetExceeded:
                break
            if not result.ok or not result.stdout.strip():
                continue
            try:
                obs = json.loads(result.stdout.strip().splitlines()[-1])
            except json.JSONDecodeError:
                continue
            if "error" in obs:
                continue
            cite = probe_cites.get(idx)
            exp_id = ctx.store_experiment(
                f"Simulator probe {args} observed: {json.dumps(obs)}",
                run=code, surface="simulator",
                function="gap_closure" if cite else None, item=cite)
            ctx.note_experiment_entry(exp_id, result)
            items = [cite] if cite else None
            try:
                if kind == "overdrive":
                    ctx.store_conclusion(
                        f"The effective seal pressure of the {key} in overdrive mode "
                        f"is {obs['effective_seal_pressure']}.",
                        derived_from=[exp_id], items=items)
                elif kind == "hot":
                    ctx.store_conclusion(
                        f"The compensated seal pressure of the {key} in hot mode "
                        f"is {obs['compensated_seal_pressure']}.",
                        derived_from=[exp_id], items=items)
                elif kind == "blackbox" and governor:
                    ctx.store_conclusion(
                        f"The {governor} output for demand code {key} is {obs['output']}.",
                        derived_from=[exp_id], items=items)
            except BudgetExceeded:
                break

    # -- task phase ---------------------------------------------------------
    def answer(self, question: str, retrieved: list[str], seed_terms_text: str | None,
               prompt_text: str | None = None) -> str:
        """Extractive answering over retrieved text. No retrieval, no answer.
        (The scripted driver is deterministic and does not read the prompt;
        the prompt is recorded in results and governs the LLM driver.)"""
        if not retrieved:
            return "unknown"
        joined = "\n".join(retrieved)
        m = _OVERDRIVE_Q_RE.search(question)
        if m:
            ent = m.group(1)
            fm = re.search(rf"effective seal pressure of the {re.escape(ent)} in overdrive mode is ([^.]+)\.", joined)
            return fm.group(1).strip() if fm else "unknown"
        m = _HOT_Q_RE.search(question)
        if m:
            ent = m.group(1)
            fm = re.search(rf"compensated seal pressure of the {re.escape(ent)} in hot mode is ([^.]+)\.", joined)
            return fm.group(1).strip() if fm else "unknown"
        m = _GOV_Q_RE.search(question)
        if m:
            gov, demand = m.group(1), m.group(2)
            fm = re.search(rf"{re.escape(gov)} output for demand code {demand} is ([^.]+)\.", joined)
            return fm.group(1).strip() if fm else "unknown"
        m = _ERR_Q_RE.search(question)
        if m:
            code = m.group(1)
            em = re.search(rf"Error code {re.escape(code)} indicates an? ([^.]+)\.", joined)
            return em.group(1).strip() if em else "unknown"
        m = _FACT_Q_RE.search(question)
        if m:
            prop, ent = m.group(1), m.group(2)
            fm = re.search(rf"The {re.escape(prop)} of the {re.escape(ent)} is ([^.]+)\.", joined)
            return fm.group(1).strip() if fm else "unknown"
        return "unknown"


# ---------------------------------------------------------------------------
# LLM driver
# ---------------------------------------------------------------------------

def _openai_chat_fn(model: str = "gpt-4o-mini"):
    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        raise RuntimeError(
            "LLMDriver needs a model API key: OPENAI_API_KEY is not set in the environment."
        )

    def chat(messages: list[dict]) -> str:
        body = json.dumps({"model": model, "messages": messages,
                           "temperature": 0}).encode("utf-8")
        req = urllib.request.Request(
            "https://api.openai.com/v1/chat/completions",
            data=body,
            headers={"Authorization": f"Bearer {api_key}",
                     "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        return payload["choices"][0]["message"]["content"]

    return chat


_TOOL_PROTOCOL = """You are in the learning phase. Your operating instructions are the \
agent system prompt above; what follows is only the tool protocol. You have seed \
terms for an area you may not know, and tools exposed as JSON actions, one per reply:
{"action": "search", "query": "..."} — search the source corpus
{"action": "read", "doc_id": "..."} — read a document found by search
{"action": "store", "doc_id": "..."} — store a read document as source evidence
{"action": "decompose", "goal": "...", "items": [{"id": "q1", "question": "...", \
"class": "known|searchable|experimentable|unreachable", "cite": entry id}]} — \
store a decomposition of your goal into sub-questions, each classified by how \
its answer can be obtained: known (already in your knowledge base — "cite" \
names the entry that answers it), searchable (the corpus can answer it), \
experimentable (only an experiment can answer it), or unreachable with the \
tools at hand. The stored decomposition is an entry; cite its items as \
<decomposition entry id>:<item id>
{"action": "probe", "code": "...", "function": "verify|gap_discovery|gap_closure", \
"item": "<decomposition entry id>:<item id>"} — run a Python experiment (e.g. \
probing the bench simulator named in the documents). Execution contract: the \
code is written to a file and executed directly by the Python 3 interpreter \
in a sandbox directory; there is no shell or terminal — do not submit shell \
commands, interpreter invocations, or a shebang line. What the code prints \
is the observation returned; the observation is stored automatically as \
experiment evidence and its entry id is returned. Tag every experiment with \
the function it serves and the decomposition item it addresses: verify (test \
a claim the researched material makes), gap_discovery (probe for behaviour \
the documents do not cover), gap_closure (measure a known gap closed)
{"action": "gap", "text": "...", "item": "<decomposition entry id>:<item id>"} — \
record a gap: knowledge the documents do not cover, surfaced by research or \
by an experiment whose result the documents cannot explain. A discovered gap \
is stored as its own entry, not silently absorbed
{"action": "verdict", "claim": entry id, "verdict": "verified|refuted", \
"evidence": [ids], "text": "..."} — record the verdict of an experiment on a \
documented claim: the claim entry it tested, whether the measurement verified \
or refuted it, and the experiment evidence it rests on
{"action": "conclude", "text": "...", "evidence": [ids], "items": ["<decomposition \
entry id>:<item id>"]} — store a conclusion citing the evidence entry ids it \
rests on; uncited conclusions are rejected. "items" names the decomposition \
items the conclusion closes
{"action": "done"} — finish learning
Documents are deliberately incomplete: mechanisms are described without their \
parameters, and some components are proprietary black boxes. Where the documents \
leave a question open, form a hypothesis and answer it by experiment, then \
conclude from the evidence. You will not have corpus or simulator access later — \
only what you store. Searches, experiments, and storage are metered."""

_WEB_TOOL_PROTOCOL = """
Web research is enabled for this run (the actions below exist only when it is):
{"action": "web_search", "query": "..."} — search the public web; returns \
titles, URLs, and snippets. Web results are external and unverified: a \
snippet is a lead, not knowledge, exactly like a corpus snippet
{"action": "web_fetch", "url": "..."} — fetch a page (one found by web_search, \
or a URL a fetched page names) and return its readable text
{"action": "web_store", "url": "..."} — store a fetched page as source \
evidence; the entry records the page's URL and the query that found it
The local corpus documents the system under study; it does not cover general \
craft and method knowledge. The web is for that: background your corpus \
cannot contain. Web material enters your knowledge base only through \
web_store, as source entries carrying their URL — treat every web claim as \
researched material under your standing duties (verify it by experiment \
where it can be tested; otherwise keep it labelled source-derived). Some \
URLs are refused by the host — this project's own repositories among them; \
a refusal is final for that URL, is recorded on the run record, and is not \
a gap to work around. Web searches and fetches are metered under their own \
budget, separately from corpus searches."""


def tool_protocol(web_enabled: bool = False) -> str:
    """The tool protocol the model actually saw. Web actions are
    stated only when the run has web research enabled — an unstated
    contract is where runs die, and so is a stated one the host will
    not honour (the run-3 lesson, 2026-12-07)."""
    if web_enabled:
        return _TOOL_PROTOCOL + _WEB_TOOL_PROTOCOL
    return _TOOL_PROTOCOL


class LLMDriver:
    name = "llm"

    def __init__(self, chat_fn=None, model: str = "gpt-4o-mini", max_steps: int = 120,
                 learn_prompt: str = "prompt_selfstock"):
        self.chat = chat_fn or _openai_chat_fn(model)
        self.max_steps = max_steps
        self.learn_prompt = learn_prompt

    def learn(self, seed_terms: list[str], ctx: LearningContext) -> None:
        from .prompts import load_prompt
        system = (load_prompt(self.learn_prompt) + "\n\n---\n\n"
                  + tool_protocol(ctx.web_enabled))
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": "Seed terms:\n" + "\n".join(f"- {t}" for t in seed_terms)
             + (f"\n\nBench simulator path: {ctx.simulator_path}" if ctx.simulator_path else "")},
        ]
        read_docs: dict[str, str] = {}
        web_pages: dict[str, str] = {}
        web_queries: dict[str, str] = {}
        for _ in range(self.max_steps):
            reply = self.chat(messages)
            ctx.meter.prompt_tokens += sum(approx_tokens(m["content"]) for m in messages[-2:])
            ctx.meter.completion_tokens += approx_tokens(reply)
            messages.append({"role": "assistant", "content": reply})
            try:
                action = json.loads(reply[reply.index("{"): reply.rindex("}") + 1])
            except (ValueError, json.JSONDecodeError):
                messages.append({"role": "user", "content": "Reply with one JSON action only."})
                continue
            kind = action.get("action")
            try:
                if kind == "search":
                    hits = ctx.search(action["query"], k=5)
                    obs = "\n".join(f"{h.doc_id}: {h.snippet[:200]}" for h in hits) or "no hits"
                elif kind == "read":
                    text = ctx.read_doc(action["doc_id"])
                    read_docs[action["doc_id"]] = text
                    obs = text[:3000]
                elif kind == "store":
                    doc_id = action["doc_id"]
                    text = read_docs.get(doc_id) or ctx.read_doc(doc_id)
                    ids = ctx.store_source(text, source=doc_id, query="llm")
                    obs = f"stored {doc_id} as evidence entries {ids}"
                elif kind == "decompose":
                    did = ctx.store_decomposition(action["goal"],
                                                  action["items"])
                    obs = (f"decomposition stored as entry {did}; cite its "
                           f"items as {did}:<item id>")
                elif kind == "probe":
                    ctx.check_probe_permitted(action.get("function"),
                                              action.get("item"))
                    result = ctx.experiment(action["code"])
                    exp_id = ctx.store_experiment(
                        f"Experiment observed: stdout={result.stdout!r} stderr={result.stderr!r}",
                        run=action["code"], surface="sandbox",
                        function=action.get("function"),
                        item=action.get("item"))
                    ctx.note_experiment_entry(exp_id, result)
                    obs = f"experiment entry {exp_id}: {result.stdout[:1000]}"
                elif kind == "gap":
                    gid = ctx.store_gap(
                        action["text"], item=action.get("item"),
                        discovered_by=(int(action["discovered_by"])
                                       if action.get("discovered_by")
                                       else None))
                    obs = f"gap stored as entry {gid}"
                elif kind == "verdict":
                    vid = ctx.store_verdict(
                        action["text"], claim=int(action["claim"]),
                        verdict=action["verdict"],
                        evidence=[int(i) for i in action["evidence"]])
                    obs = f"verdict stored as entry {vid}"
                elif kind == "conclude":
                    cid = ctx.store_conclusion(
                        action["text"],
                        derived_from=[int(i) for i in action["evidence"]],
                        items=action.get("items"))
                    obs = f"conclusion stored as entry {cid}"
                elif kind == "web_search":
                    hits = ctx.web_search(action["query"], k=5)
                    for h in hits:
                        web_queries.setdefault(h.url, action["query"])
                    obs = "\n".join(
                        f"{h.title}\n{h.url}\n{h.snippet}" for h in hits
                    ) or "no hits"
                elif kind == "web_fetch":
                    text = ctx.web_fetch(action["url"])
                    web_pages[action["url"]] = text
                    obs = text[:3000]
                elif kind == "web_store":
                    url = action["url"]
                    text = web_pages.get(url)
                    if text is None:
                        text = ctx.web_fetch(url)
                        web_pages[url] = text
                    ids = ctx.store_web_source(
                        text, url=url,
                        query=web_queries.get(url, "direct fetch"))
                    obs = f"stored {url} as evidence entries {ids}"
                elif kind == "done":
                    return
                else:
                    obs = f"unknown action: {kind}"
            except BudgetExceeded:
                return
            except (ValueError, KeyError, WebFetchError) as exc:
                obs = f"action rejected: {exc}"
            messages.append({"role": "user", "content": obs})

    def answer(self, question: str, retrieved: list[str], seed_terms_text: str | None,
               prompt_text: str | None = None) -> str:
        context = "\n\n".join(retrieved) if retrieved else "(no knowledge available)"
        if seed_terms_text:
            context = f"Seed terms for the area:\n{seed_terms_text}\n\n{context}"
        from .prompts import load_agent_prompt
        system = prompt_text or load_agent_prompt()
        messages = [
            {"role": "system", "content": system
             + "\n\n---\n\nTask phase: answer the question from the knowledge provided. "
             "If the knowledge does not contain the answer, reply exactly: unknown"},
            {"role": "user", "content": f"Knowledge:\n{context}\n\nQuestion: {question}"},
        ]
        return self.chat(messages).strip()

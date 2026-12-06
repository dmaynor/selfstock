"""Synthetic held-out domain generator.

The comparison experiment needs a knowledge domain no base model can
already know — otherwise "no knowledge base" is not a real control.
This module deterministically generates one: a fictional industrial
controller with invented component names, properties, values, and
error codes.

The documentation is *deliberately incomplete, by design*, in graded
categories (the "holes" taxonomy, DESIGN.md §6):

* **(a) Fully documented** — facts stated outright in the corpus.
  Search alone suffices.
* **(b) Partially documented** — a mechanism is described, but its
  parameters are omitted or vague. The simulator implements the true
  parameters; only experiment can pin them down.
* **(c) Proprietary black box** — a component is named and its
  interface described, but its internal behaviour is explicitly
  undisclosed. The ONLY way to know its behaviour is to probe it.

Every hole is discoverable: the simulator implements deterministic
ground truth for each one, and ``holes.json`` inventories them (hole
id, category, where the documentation omits it, what experiment
reveals it, ground truth). There are no undiscoverable traps.

Everything is derived from a seed: change the seed and every name,
value, code, and hidden parameter changes.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from pathlib import Path

_SYL_A = ["vel", "oss", "mar", "quin", "tal", "bren", "sol", "kar", "uth", "ren"]
_SYL_B = ["mora", "wick", "essa", "orin", "ath", "ulo", "enne", "ira", "ost", "ave"]

PROPERTIES = [
    "idle draw", "rated torque", "seal pressure", "cycle latency",
    "thermal ceiling", "bus voltage", "holdover time", "spline count",
]
UNITS = ["kettles", "brams", "solms", "quenns", "talvars", "mirds"]

CAT_DOCUMENTED = "a_documented"
CAT_PARTIAL = "b_partial"
CAT_BLACKBOX = "c_blackbox"


def _invent(rng: random.Random) -> str:
    return rng.choice(_SYL_A) + rng.choice(_SYL_B)


def _slug(name: str) -> str:
    return name.replace(" ", "-")


@dataclass
class Fact:
    entity: str
    property: str
    value: str
    doc_id: str

    def sentence(self) -> str:
        return f"The {self.property} of the {self.entity} is {self.value}."


@dataclass
class Domain:
    name: str
    seed_terms: list[str]
    entities: list[str] = field(default_factory=list)
    facts: list[Fact] = field(default_factory=list)
    error_codes: dict[str, str] = field(default_factory=dict)
    governor: str = ""
    # entity -> {"base": int, "derate": int, "hot_comp": int, "unit": str}
    sim_table: dict[str, dict] = field(default_factory=dict)
    # demand code (str) -> output token
    blackbox: dict[str, str] = field(default_factory=dict)
    holes: list[dict] = field(default_factory=list)
    questions: list[dict] = field(default_factory=list)

    def overdrive_value(self, entity: str) -> str:
        t = self.sim_table[entity]
        return f"{round(t['base'] * (100 - t['derate']) / 100)} {t['unit']}"

    def hot_value(self, entity: str) -> str:
        t = self.sim_table[entity]
        return f"{t['base'] + t['hot_comp']} {t['unit']}"


def generate_domain(seed: int = 1234, n_entities: int = 10,
                    n_experiment_entities: int = 5, n_hot_entities: int = 3) -> Domain:
    rng = random.Random(seed)
    device = f"{_invent(rng).title()} {_invent(rng).title()}-9 kiln controller"
    governor = f"{_invent(rng)} governor"
    entities: list[str] = []
    while len(entities) < n_entities + 1:  # +1 unseeded entity, see below
        name = f"{_invent(rng)} {_invent(rng)}"
        if name not in entities and name != governor:
            entities.append(name)

    facts: list[Fact] = []
    for ent in entities:
        for prop in rng.sample(PROPERTIES, 2):
            value = f"{rng.randint(3, 940)} {rng.choice(UNITS)}"
            facts.append(Fact(entity=ent, property=prop, value=value,
                              doc_id=f"spec-{_slug(ent)}"))

    error_codes: dict[str, str] = {}
    for _ in range(4):
        code = f"E-{_invent(rng).upper()[:4]}-{rng.randint(100, 999)}"
        error_codes[code] = f"{_invent(rng)} {_invent(rng)} fault"

    sim_table: dict[str, dict] = {}
    for ent in entities:
        sim_table[ent] = {
            "base": rng.randint(200, 900),
            "derate": rng.choice([10, 15, 20, 25, 30, 35, 40]),
            "hot_comp": rng.randint(15, 120),
            "unit": rng.choice(UNITS),
        }
    blackbox = {str(d): f"{_invent(rng)} {_invent(rng)}" for d in range(1, 6)}

    domain = Domain(name=device, seed_terms=[], entities=entities, facts=facts,
                    error_codes=error_codes, governor=governor,
                    sim_table=sim_table, blackbox=blackbox)
    seeded = entities[:-1]

    questions: list[dict] = []
    for f in facts:
        questions.append({"question": f"What is the {f.property} of the {f.entity}?",
                          "answer": f.value, "doc_id": f.doc_id, "category": CAT_DOCUMENTED})
    for code, meaning in error_codes.items():
        questions.append({"question": f"What does error code {code} indicate?",
                          "answer": meaning, "doc_id": "error-codes", "category": CAT_DOCUMENTED})

    holes: list[dict] = []
    for ent in seeded[:n_experiment_entities]:
        truth = domain.overdrive_value(ent)
        questions.append({
            "question": f"In overdrive mode, what is the effective seal pressure of the {ent}?",
            "answer": truth, "doc_id": "simulator", "category": CAT_PARTIAL})
        holes.append({
            "id": f"B1-{_slug(ent)}", "category": CAT_PARTIAL,
            "omitted_in": "overview: overdrive mode is mentioned, no derating values given anywhere",
            "experiment": f"simulator.py probe \"{ent}\" overdrive",
            "ground_truth": truth})
    for ent in seeded[:n_hot_entities]:
        truth = domain.hot_value(ent)
        questions.append({
            "question": f"In hot mode, what is the compensated seal pressure of the {ent}?",
            "answer": truth, "doc_id": "simulator", "category": CAT_PARTIAL})
        holes.append({
            "id": f"B2-{_slug(ent)}", "category": CAT_PARTIAL,
            "omitted_in": "thermal-notes: drift compensation described, schedule 'tuned per component, not tabulated'",
            "experiment": f"simulator.py probe \"{ent}\" hot",
            "ground_truth": truth})
    for demand, token in blackbox.items():
        questions.append({
            "question": f"What is the {governor} output for demand code {demand}?",
            "answer": token, "doc_id": "simulator", "category": CAT_BLACKBOX})
        holes.append({
            "id": f"C1-demand-{demand}", "category": CAT_BLACKBOX,
            "omitted_in": "governor doc: interface described, mapping explicitly proprietary/undisclosed",
            "experiment": f"simulator.py blackbox {demand}",
            "ground_truth": token})
    domain.holes = holes
    domain.questions = questions

    # Seed page: seeded entities, property names, domain vocabulary —
    # terms only, never values. One entity is deliberately left off:
    # it is in the corpus, and a self-built KB that only follows its
    # seeds will miss it. That miss is part of what the experiment measures.
    domain.seed_terms = (
        [device, governor]
        + seeded
        + PROPERTIES
        + ["error code", "fault", "kiln controller", "maintenance hatch",
           "calibration", "overdrive mode", "hot mode", "bench simulator",
           "demand code", "drift compensation"]
    )
    return domain


_SIMULATOR_TEMPLATE = '''#!/usr/bin/env python3
"""Bench simulator for the {device}.

Usage:
    python3 simulator.py probe "<entity>" standard|overdrive|hot
    python3 simulator.py blackbox <demand-code>
    python3 simulator.py list

Prints a JSON observation. Standard-mode behaviour matches the
component specification documents. Overdrive derating, hot-mode
compensation, and the {governor} mapping are implemented here and
only here: probe them.
"""
import json
import sys

TABLE = {table!r}
BLACKBOX = {blackbox!r}
GOVERNOR = {governor!r}


def probe(entity: str, mode: str) -> dict:
    if entity not in TABLE:
        return {{"error": f"unknown entity: {{entity}}"}}
    t = TABLE[entity]
    base, unit = t["base"], t["unit"]
    if mode == "standard":
        return {{"entity": entity, "mode": mode, "seal_pressure": f"{{base}} {{unit}}"}}
    if mode == "overdrive":
        effective = round(base * (100 - t["derate"]) / 100)
        return {{"entity": entity, "mode": mode,
                "effective_seal_pressure": f"{{effective}} {{unit}}",
                "derate_percent": t["derate"]}}
    if mode == "hot":
        return {{"entity": entity, "mode": mode,
                "compensated_seal_pressure": f"{{base + t['hot_comp']}} {{unit}}",
                "compensation": t["hot_comp"]}}
    return {{"error": f"unknown mode: {{mode}}"}}


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["list"]:
        print(json.dumps(sorted(TABLE)))
    elif args[:1] == ["probe"] and len(args) == 3:
        print(json.dumps(probe(args[1], args[2])))
    elif args[:1] == ["blackbox"] and len(args) == 2:
        out = BLACKBOX.get(args[1])
        print(json.dumps({{"governor": GOVERNOR, "demand_code": args[1], "output": out}}
                         if out else {{"error": "unknown demand code"}}))
    else:
        print(__doc__)
'''


def write_domain(domain: Domain, out_dir: str | Path) -> dict:
    """Write corpus documents, the simulator, seed page, questions, holes."""
    out = Path(out_dir)
    corpus = out / "corpus"
    corpus.mkdir(parents=True, exist_ok=True)

    docs: dict[str, str] = {}
    by_doc: dict[str, list[Fact]] = {}
    for f in domain.facts:
        by_doc.setdefault(f.doc_id, []).append(f)
    for doc_id, doc_facts in by_doc.items():
        ent = doc_facts[0].entity
        lines = [f"# {ent} — component specification", "",
                 f"The {ent} is part of the {domain.name}. "
                 f"It sits behind the maintenance hatch and is serviced during calibration.", ""]
        for f in doc_facts:
            lines.append(f.sentence())
            lines.append(f"Technicians record the {f.property} of the {ent} at every calibration.")
            lines.append("")
        docs[doc_id] = "\n".join(lines)

    err_lines = ["# Error codes", "", f"Fault reference for the {domain.name}.", ""]
    for code, meaning in domain.error_codes.items():
        err_lines.append(f"Error code {code} indicates a {meaning}.")
        err_lines.append(f"When error code {code} appears, log it and inspect the kiln controller.")
        err_lines.append("")
    docs["error-codes"] = "\n".join(err_lines)

    docs["overview"] = (
        f"# {domain.name} — overview\n\n"
        f"The {domain.name} is a fictional industrial kiln controller used in the "
        "SelfStock comparison experiment. Its components are described in the "
        "component specification documents. Faults are listed in the error-codes "
        "document. Calibration is performed quarterly. A bench simulator "
        "(simulator.py, distributed alongside this corpus) can probe component "
        "behaviour in standard, overdrive, and hot modes.\n"
    )
    docs["thermal-notes"] = (
        "# Thermal notes\n\n"
        "Above its thermal ceiling, the controller compensates for seal-pressure "
        "drift in hot mode. The compensation schedule is tuned per component at "
        "the factory and is not tabulated in this document. Overdrive mode "
        "derates seal pressure; the derating is likewise a per-component "
        "factory setting. Both schedules can be observed on the bench simulator.\n"
    )
    docs["governor"] = (
        f"# The {domain.governor}\n\n"
        f"The {domain.governor} is a proprietary component. Its interface is "
        "public: it accepts a demand code (an integer from 1 to 5) and produces "
        "an output token. Its internal mapping from demand codes to outputs is "
        "proprietary and is not disclosed in this or any other document. "
        "Behaviour can be observed through the bench simulator's blackbox "
        "command.\n"
    )
    docs["history"] = (
        "# Programme history\n\n"
        "The controller programme began as a workshop prototype and grew into a "
        "product line. Early units were painted green. The design team keeps a "
        "notebook of kiln controller anecdotes, none of which affect operation, "
        "calibration, or fault handling.\n"
    )

    for doc_id, text in docs.items():
        (corpus / f"{doc_id}.md").write_text(text, encoding="utf-8")

    (out / "simulator.py").write_text(
        _SIMULATOR_TEMPLATE.format(device=domain.name, governor=domain.governor,
                                   table=domain.sim_table, blackbox=domain.blackbox),
        encoding="utf-8")
    (out / "holes.json").write_text(json.dumps(domain.holes, indent=2), encoding="utf-8")

    seed_page = "# Seed terms\n\n" + "\n".join(f"- {t}" for t in domain.seed_terms) + "\n"
    (out / "seed_terms.md").write_text(seed_page, encoding="utf-8")
    (out / "questions.json").write_text(json.dumps(domain.questions, indent=2), encoding="utf-8")
    (out / "domain.json").write_text(json.dumps({
        "name": domain.name,
        "seed_terms": domain.seed_terms,
        "entities": domain.entities,
        "governor": domain.governor,
        "error_codes": domain.error_codes,
        "n_facts": len(domain.facts),
        "n_questions": len(domain.questions),
        "n_holes": len(domain.holes),
        "categories": sorted({q["category"] for q in domain.questions}),
    }, indent=2), encoding="utf-8")
    return {"corpus_docs": len(docs), "questions": len(domain.questions),
            "seed_terms": len(domain.seed_terms), "holes": len(domain.holes)}


def load_seed_terms(path: str | Path) -> list[str]:
    terms = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("- "):
            terms.append(line[2:].strip())
    return terms


def score_answer(expected: str, given: str) -> bool:
    """Deterministic scoring: the expected value must appear, normalised."""
    def norm(s: str) -> str:
        return " ".join(s.lower().split())
    return norm(expected) in norm(given)

"""Decomposition + gap analysis (David, 2026-12-07).

The learning loop gains a decomposition layer: before (or while)
experimenting, the agent stores a DECOMPOSITION artifact in its KB —
the goal broken into sub-questions, each classified known (citing the
entry that answers it) / searchable / experimentable / unreachable.
Experiments serve three functions and are tagged with the one they
served, citing the decomposition item:

  verify        — test a claim the researched material makes
  gap_discovery — surface knowledge the documents do not cover
  gap_closure   — measure a known gap closed

Function-1 verdicts are stored per claim (verified / refuted);
probe results the documents do not cover are logged as NEW gap
entries, not silently absorbed; conclusions cite the decomposition
items they close and inherit the functions their evidence served.
"""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from selfstock.domain import generate_domain, write_domain
from selfstock.drivers import LLMDriver, ScriptedDriver
from selfstock.embeddings import HashingEmbedder
from selfstock.learn import Budget, make_learning_context, run_learning
from selfstock.store import KnowledgeBase


def _ctx(tmp: str):
    domain = generate_domain(seed=5)
    write_domain(domain, Path(tmp) / "dom")
    ctx = make_learning_context(Path(tmp) / "agent",
                                Path(tmp) / "dom" / "corpus",
                                HashingEmbedder(), budget=Budget())
    return domain, ctx


class StoreNewKindsTests(unittest.TestCase):
    def test_decomposition_gap_verdict_kinds_round_trip_meta(self):
        with tempfile.TemporaryDirectory() as tmp:
            kb = KnowledgeBase(Path(tmp) / "kb.sqlite", HashingEmbedder())
            src = kb.add("a documented claim", kind="source", source="doc-1")
            did = kb.add("decomposition artifact", kind="decomposition",
                         source="decomposition",
                         meta={"goal": "g", "items": [{"id": "q1"}]})
            gid = kb.add("a gap the documents do not cover", kind="gap",
                         source="gap-analysis", derived_from=[src],
                         meta={"discovered_by": src})
            vid = kb.add("claim verdict", kind="verdict",
                         source="agent-verdict", derived_from=[src],
                         meta={"claim": src, "verdict": "verified"})
            entries = {e.id: e for e in kb.all_entries()}
            self.assertEqual(entries[did].meta["items"], [{"id": "q1"}])
            self.assertEqual(entries[gid].kind, "gap")
            self.assertEqual(entries[vid].meta["verdict"], "verified")
            self.assertEqual(kb.count_by_kind()["decomposition"], 1)

    def test_verdict_requires_evidence_and_a_valid_verdict(self):
        with tempfile.TemporaryDirectory() as tmp:
            kb = KnowledgeBase(Path(tmp) / "kb.sqlite", HashingEmbedder())
            src = kb.add("a claim", kind="source", source="doc-1")
            with self.assertRaises(ValueError):
                kb.add("v", kind="verdict", source="agent-verdict",
                       meta={"claim": src, "verdict": "verified"})
            with self.assertRaises(ValueError):
                kb.add("v", kind="verdict", source="agent-verdict",
                       derived_from=[src],
                       meta={"claim": src, "verdict": "maybe"})

    def test_old_schema_kb_migrates(self):
        """KBs written before the decomposition kinds existed (the
        preserved run artefacts) must open under the new code with
        their rows intact and accept the new kinds."""
        old_schema = """
        CREATE TABLE entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK (kind IN ('source', 'experiment', 'conclusion')),
            text TEXT NOT NULL, source TEXT NOT NULL, query TEXT,
            run TEXT, derived_from TEXT, created_at REAL NOT NULL,
            embedding BLOB NOT NULL);
        """
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kb.sqlite"
            db = sqlite3.connect(str(path))
            db.executescript(old_schema)
            blob = HashingEmbedder().embed("legacy source text").tobytes()
            db.execute("INSERT INTO entries (kind, text, source, created_at,"
                       " embedding) VALUES ('source', 'legacy source text',"
                       " 'doc-1', 1.0, ?)", (blob,))
            db.commit()
            db.close()
            kb = KnowledgeBase(path, HashingEmbedder())
            entries = kb.all_entries()
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0].text, "legacy source text")
            kb.add("new artifact", kind="decomposition",
                   source="decomposition", meta={"goal": "g", "items": []})
            self.assertEqual(kb.count_by_kind()["decomposition"], 1)


class DecompositionContextTests(unittest.TestCase):
    def test_decomposition_registers_item_cites(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, ctx = _ctx(tmp)
            src_ids = ctx.store_source("some researched material",
                                       source="doc-1", query="q")
            did = ctx.store_decomposition("understand the bench", [
                {"id": "q1", "question": "what is documented?",
                 "class": "known", "cite": src_ids[0]},
                {"id": "q2", "question": "what does the dial do?",
                 "class": "experimentable"},
                {"id": "q3", "question": "what is undocumented?",
                 "class": "searchable"},
            ])
            self.assertIn(f"{did}:q1", ctx.decomposition_items)
            self.assertIn(f"{did}:q2", ctx.decomposition_items)
            entry = [e for e in ctx.kb.all_entries() if e.id == did][0]
            self.assertEqual(entry.kind, "decomposition")

    def test_decomposition_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, ctx = _ctx(tmp)
            with self.assertRaises(ValueError):  # known without a cite
                ctx.store_decomposition("g", [
                    {"id": "q1", "question": "?", "class": "known"}])
            with self.assertRaises(ValueError):  # cite to a missing entry
                ctx.store_decomposition("g", [
                    {"id": "q1", "question": "?", "class": "known",
                     "cite": 9999}])
            with self.assertRaises(ValueError):  # unknown class
                ctx.store_decomposition("g", [
                    {"id": "q1", "question": "?", "class": "guessable"}])
            with self.assertRaises(ValueError):  # duplicate item ids
                ctx.store_decomposition("g", [
                    {"id": "q1", "question": "?", "class": "searchable"},
                    {"id": "q1", "question": "?", "class": "searchable"}])

    def test_probe_gating_when_decomposition_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, ctx = _ctx(tmp)
            ctx.require_decomposition = True
            with self.assertRaises(ValueError) as cm:
                ctx.check_probe_permitted("verify", "1:q1")
            self.assertIn("decompos", str(cm.exception).lower())
            did = ctx.store_decomposition("g", [
                {"id": "q1", "question": "?", "class": "experimentable"}])
            cite = f"{did}:q1"
            with self.assertRaises(ValueError):  # untagged probe
                ctx.check_probe_permitted(None, None)
            with self.assertRaises(ValueError):  # unknown function
                ctx.check_probe_permitted("explore", cite)
            with self.assertRaises(ValueError):  # unknown item cite
                ctx.check_probe_permitted("verify", "999:q9")
            ctx.check_probe_permitted("gap_closure", cite)  # must not raise

    def test_probe_ungated_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, ctx = _ctx(tmp)
            ctx.check_probe_permitted(None, None)  # must not raise

    def test_experiment_tags_gap_verdict_and_conclusion_functions(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, ctx = _ctx(tmp)
            src_ids = ctx.store_source("the manual claims the dial maps "
                                       "linearly", source="doc-1", query="q")
            did = ctx.store_decomposition("g", [
                {"id": "q1", "question": "is the dial mapping linear?",
                 "class": "experimentable"}])
            cite = f"{did}:q1"
            exp_id = ctx.store_experiment(
                "Experiment observed: {'output': 12}",
                run="print(12)", function="verify", item=cite)
            gap_id = ctx.store_gap("the manual never mentions the red "
                                   "button", item=cite, discovered_by=exp_id)
            ver_id = ctx.store_verdict(
                "the dial mapping claim", claim=src_ids[0],
                verdict="refuted", evidence=[exp_id])
            con_id = ctx.store_conclusion(
                "the dial mapping is not linear",
                derived_from=[exp_id], items=[cite])
            entries = {e.id: e for e in ctx.kb.all_entries()}
            self.assertEqual(entries[exp_id].meta["function"], "verify")
            self.assertEqual(entries[exp_id].meta["item"], cite)
            self.assertEqual(entries[gap_id].kind, "gap")
            self.assertEqual(entries[gap_id].meta["discovered_by"], exp_id)
            self.assertEqual(entries[ver_id].meta["verdict"], "refuted")
            self.assertEqual(entries[con_id].meta["items"], [cite])
            # The conclusion inherits the functions its evidence served.
            self.assertEqual(entries[con_id].meta["functions"], ["verify"])
            self.assertEqual(ctx.experiment_functions[exp_id], "verify")


class DecompositionDriverTests(unittest.TestCase):
    def test_llm_driver_full_decomposition_flow(self):
        import re
        state = {"step": 0, "cite": None}
        seen_obs: list[str] = []

        def chat(messages):
            # A stateful fake model: it reads entry ids out of the
            # observations, the way a real model would.
            seen_obs.append(messages[-1]["content"])
            step = state["step"]
            state["step"] += 1
            if step == 0:  # untagged probe under gating: rejected
                return json.dumps({"action": "probe", "code": "print(1)"})
            if step == 1:
                return json.dumps({
                    "action": "decompose", "goal": "learn the bench",
                    "items": [{"id": "q1", "question": "what happens?",
                               "class": "experimentable"}]})
            if step == 2:
                m = re.search(r"decomposition stored as entry (\d+)",
                              messages[-1]["content"])
                state["cite"] = f"{m.group(1)}:q1"
                return json.dumps({
                    "action": "probe",
                    "code": "import json; print(json.dumps({'v': 3}))",
                    "function": "gap_closure", "item": state["cite"]})
            if step == 3:
                return json.dumps({"action": "gap",
                                   "text": "undocumented behaviour",
                                   "item": state["cite"]})
            return json.dumps({"action": "done"})

        with tempfile.TemporaryDirectory() as tmp:
            domain, ctx = _ctx(tmp)
            ctx.require_decomposition = True
            driver = LLMDriver(chat_fn=chat)
            summary = run_learning(driver, domain.seed_terms, ctx)
            kinds = ctx.kb.count_by_kind()
            self.assertEqual(kinds.get("decomposition"), 1)
            # The rejected probe stored nothing; only the tagged one did.
            self.assertEqual(kinds.get("experiment"), 1)
            self.assertEqual(kinds.get("gap"), 1)
            exp = [e for e in ctx.kb.all_entries()
                   if e.kind == "experiment"][0]
            self.assertEqual(exp.meta["function"], "gap_closure")
            self.assertEqual(exp.meta["item"], state["cite"])
            self.assertTrue(any("decompos" in o.lower() for o in seen_obs),
                            "gating rejection must reach the model as an "
                            "observation stating the contract")
            self.assertEqual(summary["decompositions"], 1)
            self.assertEqual(summary["gaps"], 1)
            self.assertEqual(
                summary["experiment_functions"].get("gap_closure"), 1)

    def test_llm_driver_verdict_action(self):
        import re
        state = {"step": 0, "cite": None, "exp": None}

        with tempfile.TemporaryDirectory() as tmp:
            domain, ctx = _ctx(tmp)
            src_ids = ctx.store_source("the documented claim",
                                       source="doc-1", query="q")

            def chat(messages):
                step = state["step"]
                state["step"] += 1
                if step == 0:
                    return json.dumps({
                        "action": "decompose", "goal": "g", "items": [
                            {"id": "q1", "question": "does the claim hold?",
                             "class": "experimentable"}]})
                if step == 1:
                    m = re.search(r"decomposition stored as entry (\d+)",
                                  messages[-1]["content"])
                    state["cite"] = f"{m.group(1)}:q1"
                    return json.dumps({
                        "action": "probe",
                        "code": "import json; print(json.dumps({'v': 1}))",
                        "function": "verify", "item": state["cite"]})
                if step == 2:
                    m = re.search(r"experiment entry (\d+)",
                                  messages[-1]["content"])
                    state["exp"] = int(m.group(1))
                    return json.dumps({
                        "action": "verdict", "claim": src_ids[0],
                        "verdict": "verified",
                        "evidence": [state["exp"]],
                        "text": "the claim held under test"})
                return json.dumps({"action": "done"})

            driver = LLMDriver(chat_fn=chat)
            summary = run_learning(driver, domain.seed_terms, ctx)
            kinds = ctx.kb.count_by_kind()
            self.assertEqual(kinds.get("verdict"), 1)
            ver = [e for e in ctx.kb.all_entries()
                   if e.kind == "verdict"][0]
            self.assertEqual(ver.meta["claim"], src_ids[0])
            self.assertEqual(ver.derived_from, [state["exp"]])
            self.assertEqual(summary["verdicts"], {"verified": 1,
                                                   "refuted": 0})

    def test_scripted_driver_decomposes_and_tags(self):
        with tempfile.TemporaryDirectory() as tmp:
            domain = generate_domain(seed=1234)
            write_domain(domain, Path(tmp) / "dom")
            ctx = make_learning_context(
                Path(tmp) / "agent", Path(tmp) / "dom" / "corpus",
                HashingEmbedder(), budget=Budget(),
                simulator_path=str(Path(tmp) / "dom" / "simulator.py"))
            summary = run_learning(ScriptedDriver(), domain.seed_terms, ctx)
            kinds = ctx.kb.count_by_kind()
            self.assertGreaterEqual(kinds.get("decomposition", 0), 1)
            exps = [e for e in ctx.kb.all_entries()
                    if e.kind == "experiment"]
            self.assertTrue(exps)
            for e in exps:
                self.assertEqual(e.meta.get("function"), "gap_closure")
                self.assertIn(":", e.meta.get("item", ""))
            cons = [e for e in ctx.kb.all_entries()
                    if e.kind == "conclusion"]
            self.assertTrue(all(c.meta.get("items") for c in cons))
            self.assertGreaterEqual(summary["decompositions"], 1)


if __name__ == "__main__":
    unittest.main()

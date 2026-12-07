"""Pipeline tests: store provenance, hole discoverability, condition
isolation, scoring, and the end-to-end comparison run."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from selfstock.domain import generate_domain, score_answer, write_domain
from selfstock.drivers import ScriptedDriver
from selfstock.embeddings import HashingEmbedder
from selfstock.experiment import run_experiment
from selfstock.store import KnowledgeBase, chunk_text
from selfstock.task import TaskAgent


def _kb(tmp: str) -> KnowledgeBase:
    return KnowledgeBase(Path(tmp) / "kb.sqlite", HashingEmbedder())


class StoreProvenanceTests(unittest.TestCase):
    def test_source_entry_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            kb = _kb(tmp)
            eid = kb.add("some evidence text", kind="source", source="doc-1", query="q")
            self.assertEqual(kb.count(), 1)
            self.assertEqual(kb.all_entries()[0].id, eid)

    def test_conclusion_without_evidence_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            kb = _kb(tmp)
            with self.assertRaises(ValueError):
                kb.add("a conclusion from nothing", kind="conclusion",
                       source="agent-conclusion", derived_from=[])
            with self.assertRaises(ValueError):
                kb.add("a conclusion from nothing", kind="conclusion",
                       source="agent-conclusion")
            self.assertEqual(kb.count(), 0)

    def test_conclusion_citing_missing_evidence_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            kb = _kb(tmp)
            with self.assertRaises(ValueError):
                kb.add("cites a ghost", kind="conclusion",
                       source="agent-conclusion", derived_from=[999])

    def test_experiment_requires_run_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            kb = _kb(tmp)
            with self.assertRaises(ValueError):
                kb.add("observed something", kind="experiment", source="simulator")

    def test_experiment_stored_and_cited_by_conclusion(self):
        with tempfile.TemporaryDirectory() as tmp:
            kb = _kb(tmp)
            exp_id = kb.add("probe overdrive observed effective seal pressure 100 brams",
                            kind="experiment", source="simulator",
                            run="simulator.py probe 'x y' overdrive")
            src_id = kb.add("spec text about x y", kind="source", source="spec-x-y", query="x y")
            con_id = kb.add("The effective seal pressure of the x y in overdrive mode is 100 brams.",
                            kind="conclusion", source="agent-conclusion",
                            derived_from=[exp_id, src_id])
            kinds = kb.count_by_kind()
            self.assertEqual(kinds, {"experiment": 1, "source": 1, "conclusion": 1})
            hits = kb.search("effective seal pressure of the x y in overdrive mode", k=3)
            self.assertIn(con_id, [h.id for h in hits])
            self.assertEqual(hits[0].kind, "conclusion")


class DomainHoleTests(unittest.TestCase):
    def test_every_hole_is_discoverable_by_experiment(self):
        with tempfile.TemporaryDirectory() as tmp:
            domain = generate_domain(seed=1234)
            write_domain(domain, tmp)
            holes = json.loads((Path(tmp) / "holes.json").read_text())
            self.assertTrue(holes)
            cats = {h["category"] for h in holes}
            self.assertEqual(cats, {"b_partial", "c_blackbox"})
            sim = str(Path(tmp) / "simulator.py")
            for hole in holes:
                parts = hole["experiment"].replace("simulator.py ", "").split(" ", 1)
                # experiment strings look like: probe "<entity>" overdrive
                rest = parts[1] if len(parts) > 1 else ""
                if rest.startswith('"'):
                    entity, mode = rest.rsplit('" ', 1)
                    argv = [sys.executable, sim, "probe", entity.strip('"'), mode]
                    key = ("effective_seal_pressure" if mode == "overdrive"
                           else "compensated_seal_pressure")
                else:
                    argv = [sys.executable, sim, "blackbox", rest.strip()]
                    key = "output"
                out = subprocess.run(argv, capture_output=True, text=True, timeout=30)
                obs = json.loads(out.stdout.strip())
                self.assertEqual(str(obs[key]), hole["ground_truth"],
                                 f"hole {hole['id']} not discoverable")

    def test_hole_answers_not_in_corpus(self):
        """Ground truth for holes must not be findable verbatim in the docs:
        otherwise the category measures reading, not experiment."""
        with tempfile.TemporaryDirectory() as tmp:
            domain = generate_domain(seed=1234)
            write_domain(domain, tmp)
            corpus_text = "\n".join(
                p.read_text() for p in (Path(tmp) / "corpus").glob("*.md"))
            for hole in domain.holes:
                self.assertNotIn(hole["ground_truth"], corpus_text, hole["id"])


class ScoringAndIsolationTests(unittest.TestCase):
    def test_score_answer(self):
        self.assertTrue(score_answer("100 brams", "The answer is 100 brams."))
        self.assertFalse(score_answer("100 brams", "unknown"))

    def test_chunking(self):
        chunks = chunk_text("para one is here.\n\npara two is here.", max_chars=20)
        self.assertTrue(all(len(c) <= 30 for c in chunks))
        self.assertGreaterEqual(len(chunks), 2)

    def test_condition_a_has_no_corpus_access(self):
        """A TaskAgent with kb=None must retrieve nothing and know nothing."""
        domain = generate_domain(seed=99)
        agent = TaskAgent(ScriptedDriver(), kb=None)
        for q in domain.questions:
            self.assertEqual(agent.answer(q["question"]), "unknown")
        self.assertEqual(agent.meter.retrieval_calls, 0)


class AgentPromptTests(unittest.TestCase):
    def test_all_condition_prompts_exist_and_share_the_spine(self):
        from selfstock.prompts import PROMPT_NAMES, load_prompt, prompt_path
        self.assertEqual(len(PROMPT_NAMES), 6)
        for name in PROMPT_NAMES:
            self.assertIsNotNone(prompt_path(name), name)
            text = " ".join(load_prompt(name).lower().split())
            if name == "prompt_selfstock_minimal":
                # The ablation prompt withholds coaching by design; it
                # must be much shorter than the full SelfStock prompt.
                self.assertLess(len(text), len(load_prompt("prompt_selfstock")) // 4)
                continue
            for needle in ["decompose", "never invent", "evidence"]:
                self.assertIn(needle, text, f"{name}: {needle}")

    def test_selfstock_prompt_carries_the_discipline(self):
        from selfstock.prompts import load_prompt
        text = load_prompt("prompt_selfstock").lower()
        for needle in ["research first", "ttp", "gap", "hypothesis",
                       "prediction", "never invent a value", "cites the evidence", "failed"]:
            self.assertIn(needle, text, needle)

    def test_llm_driver_sends_prompt_as_system_message(self):
        from selfstock.drivers import LLMDriver
        from selfstock.prompts import load_prompt
        seen = {}

        def fake_chat(messages):
            seen.setdefault("first_system", messages[0]["content"])
            return '{"action": "done"}'

        driver = LLMDriver(chat_fn=fake_chat)
        with tempfile.TemporaryDirectory() as tmp:
            from selfstock.learn import Budget, make_learning_context
            from selfstock.embeddings import HashingEmbedder
            domain = generate_domain(seed=5)
            write_domain(domain, Path(tmp) / "dom")
            ctx = make_learning_context(Path(tmp) / "agent",
                                        Path(tmp) / "dom" / "corpus",
                                        HashingEmbedder(), budget=Budget())
            driver.learn(domain.seed_terms, ctx)
        self.assertIn(load_prompt("prompt_selfstock")[:200], seen["first_system"])


class ToolProtocolContractTests(unittest.TestCase):
    """The probe action's execution contract must be STATED, not
    assumed (David, 2026-12-07): ExperimentBox always invokes the
    Python interpreter on a written file, but the protocol text
    originally never said so, and a model that guesses the code
    field is a terminal submits shell text as 'code'. The contract
    text states the mechanics only — nothing about any bench, its
    probes, or the system's capabilities."""

    def test_protocol_states_the_execution_contract(self):
        from selfstock.drivers import _TOOL_PROTOCOL
        text = _TOOL_PROTOCOL.lower()
        for needle in ("python 3 interpreter", "no shell or terminal",
                       "shebang", "what the code prints"):
            self.assertIn(needle, text, needle)


class ExperimentExecutionAccountingTests(unittest.TestCase):
    """Attempted is not executed. Regression for the Lantern run-3
    defect (2026-12-07): a real learning run stored 15 probe attempts
    that all errored on construction as 'experiment' entries, and the
    run record's checks read green with zero measurements taken. The
    attempts are evidence — the capability map being drawn — but a
    run with no executed experiment must not present as one where
    experimentation occurred."""

    def _run_scripted_replies(self, tmp: str, replies: list[str]):
        from selfstock.drivers import LLMDriver
        from selfstock.learn import Budget, make_learning_context, run_learning
        domain = generate_domain(seed=5)
        write_domain(domain, Path(tmp) / "dom")
        ctx = make_learning_context(Path(tmp) / "agent",
                                    Path(tmp) / "dom" / "corpus",
                                    HashingEmbedder(), budget=Budget())
        it = iter(replies)
        driver = LLMDriver(chat_fn=lambda messages: next(it))
        summary = run_learning(driver, domain.seed_terms, ctx)
        return summary, ctx

    def test_errored_probes_are_attempts_not_executions(self):
        replies = [
            json.dumps({"action": "probe", "code": "python3 /bench --help"}),
            json.dumps({"action": "probe", "code": "import no_such_module_xyz"}),
            json.dumps({"action": "done"}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            summary, ctx = self._run_scripted_replies(tmp, replies)
            self.assertEqual(summary["experiment_calls"], 2)
            self.assertEqual(summary["experiments_executed"], 0)
            self.assertEqual(summary["executed_experiment_entry_ids"], [])
            # Attempts are still stored — they are capability-map
            # evidence — they just cannot pose as measurements.
            self.assertEqual(ctx.kb.count_by_kind().get("experiment"), 2)

    def test_successful_probe_is_an_execution_with_stored_evidence(self):
        code = "import json; print(json.dumps({'observed': 44.5}))"
        replies = [
            json.dumps({"action": "probe", "code": code}),
            json.dumps({"action": "done"}),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            summary, ctx = self._run_scripted_replies(tmp, replies)
            self.assertEqual(summary["experiment_calls"], 1)
            self.assertEqual(summary["experiments_executed"], 1)
            self.assertEqual(len(summary["executed_experiment_entry_ids"]), 1)

    def test_result_is_measurement_predicate(self):
        from selfstock.learn import result_is_measurement
        from selfstock.tools import ExperimentResult
        self.assertFalse(result_is_measurement(ExperimentResult(
            ok=True, stdout='{"error": "unknown probe: x"}', stderr="", returncode=0)))
        self.assertFalse(result_is_measurement(ExperimentResult(
            ok=False, stdout="", stderr="SyntaxError", returncode=1)))
        self.assertFalse(result_is_measurement(ExperimentResult(
            ok=True, stdout="  ", stderr="", returncode=0)))
        self.assertTrue(result_is_measurement(ExperimentResult(
            ok=True, stdout='{"compensated": 44.5}', stderr="", returncode=0)))
        self.assertTrue(result_is_measurement(ExperimentResult(
            ok=True, stdout="plain observation text", stderr="", returncode=0)))
        # A snippet that wraps the bench's refusal in its own print
        # still only holds a refusal (Lantern run 5, 2026-12-07: the
        # adapter's {"error": "unknown probe"} came back embedded in
        # the snippet's stdout and must not count as a measurement).
        self.assertFalse(result_is_measurement(ExperimentResult(
            ok=True, stdout='stdout: {"error": "unknown probe: kiln"}\n\nstderr: \n',
            stderr="", returncode=0)))
        self.assertTrue(result_is_measurement(ExperimentResult(
            ok=True, stdout='stdout: {"probe": "mce", "compensated": 44.5}\n\nstderr: \n',
            stderr="", returncode=0)))


class EndToEndTests(unittest.TestCase):
    def test_experiment_runs_and_reports_per_category(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = run_experiment(Path(tmp) / "run", seed=1234)
            conds = results["conditions"]
            self.assertEqual(conds["A_no_kb"]["score"], 0.0)
            self.assertEqual(conds["B_terms_only"]["score"], 0.0)
            for r in conds.values():
                self.assertEqual(set(r["per_category"]),
                                 {"a_documented", "b_partial", "c_blackbox"})
            # Strong RAG aces what is documented and cannot invent the rest.
            self.assertGreaterEqual(
                conds["C_handed_rag"]["per_category"]["a_documented"]["score"], 0.9)
            self.assertEqual(
                conds["C_handed_rag"]["per_category"]["c_blackbox"]["score"], 0.0)
            # The scripted self-built driver discovers the holes.
            self.assertEqual(
                conds["D_self_built"]["per_category"]["c_blackbox"]["score"], 1.0)
            self.assertEqual(
                conds["D_self_built"]["per_category"]["b_partial"]["score"], 1.0)
            self.assertIsNotNone(conds["D_self_built"]["learning"])
            self.assertGreater(conds["D_self_built"]["kb_by_kind"]["conclusion"], 0)
            self.assertGreater(conds["D_self_built"]["kb_by_kind"]["experiment"], 0)
            # F: RAG + task-time experimentation also discovers the holes,
            # on the spot, with no learning phase.
            self.assertEqual(
                conds["F_rag_experiment"]["per_category"]["c_blackbox"]["score"], 1.0)
            self.assertEqual(
                conds["F_rag_experiment"]["per_category"]["b_partial"]["score"], 1.0)
            self.assertGreater(
                conds["F_rag_experiment"]["task_meter"]["experiment_calls"], 0)
            # Every condition recorded the prompt it ran under, by hash,
            # and the main conditions' prompts are all distinct files.
            shas = {n: conds[n]["prompt_sha256"] for n in
                    ("A_no_kb", "B_terms_only", "C_handed_rag", "D_self_built", "F_rag_experiment")}
            self.assertEqual(len(set(shas.values())), 5)


if __name__ == "__main__":
    unittest.main()

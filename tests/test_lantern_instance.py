"""Lantern instance pack tests: seed page shape, prompt binding,
instance config consistency, and the experiment adapter.

The corpus/RAG builds are covered by their own committed probe
results (instances/lantern/rag/probes.json); these tests cover the
pack's static invariants and run the adapter's fast in-process
kiln probes for real.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "src"))

from selfstock.domain import load_seed_terms          # noqa: E402
from selfstock.prompts import prompt_sha256           # noqa: E402

PACK = ROOT / "instances" / "lantern"


class SeedTermsTests(unittest.TestCase):
    def test_seed_page_parses_and_is_terms_only(self):
        terms = load_seed_terms(PACK / "seed_terms.md")
        self.assertGreaterEqual(len(terms), 60)
        # A terms page carries vocabulary, never values: no term may
        # contain a digit-bearing quantity or a sentence. (Names that
        # are themselves vocabulary — LTP/1, KI-1 — are fine; they
        # are identifiers, not facts.)
        for t in terms:
            self.assertNotIn("  ", t)
            self.assertLess(len(t), 40, t)
        joined = " ".join(terms).lower()
        for fact_word in ("seconds", "percent", "threshold is", "gives",
                          "raises", "resets"):
            self.assertNotIn(fact_word, joined)


class InstanceConfigTests(unittest.TestCase):
    def test_prompt_binding_matches_prompts_dir(self):
        cfg = json.loads((PACK / "instance.json").read_text())
        self.assertEqual(cfg["prompt"]["name"], "prompt_selfstock")
        self.assertEqual(cfg["prompt"]["sha256"],
                         prompt_sha256("prompt_selfstock"))
        self.assertEqual(cfg["condition"], "D_self_built")

    def test_pack_files_exist(self):
        for name in ("seed_terms.md", "instance.json", "build_corpus.py",
                     "build_rag.py", "probes_rag.py", "lantern_probe.py",
                     "smoke_test.py", "README.md"):
            self.assertTrue((PACK / name).is_file(), name)


class AdapterTests(unittest.TestCase):
    def _run(self, *args: str) -> dict:
        proc = subprocess.run(
            [sys.executable, str(PACK / "lantern_probe.py"), *args],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_list(self):
        out = self._run("list")
        self.assertIn("kiln-coupling", out["probes"])

    def test_kiln_coupling_observes_a_difference(self):
        out = self._run("kiln-coupling")
        self.assertGreater(out["fuel_flow_90_temperature_c"],
                           out["fuel_flow_0_temperature_c"])

    def test_kiln_door_observation(self):
        out = self._run("kiln-door")
        self.assertGreater(out["bake_elapsed_before_door_s"], 0)


if __name__ == "__main__":
    unittest.main()

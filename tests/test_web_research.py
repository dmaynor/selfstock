"""Web research tests (David, 2026-12-07): the tool, the blocklist,
provenance, and the budget — all with a mocked transport. No live
web in the suite: the fake http_get serves fixtures by URL shape,
exactly as the real one returns (status, content_type, text)."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from selfstock.drivers import LLMDriver, tool_protocol        # noqa: E402
from selfstock.embeddings import HashingEmbedder              # noqa: E402
from selfstock.learn import (Budget, BudgetExceeded,          # noqa: E402
                             LearningContext, run_learning)
from selfstock.store import KnowledgeBase                     # noqa: E402
from selfstock.tools import (CorpusSearch, ExperimentBox,     # noqa: E402
                             WebFetchError, WebRefused,
                             WebResearch, blocked_reason)

DDG_HTML = """<html><body>
<div class="result">
  <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fstate-machines&amp;rut=abc">State Machine Inference, Practically</a>
  <a class="result__snippet">Inferring a state machine from observed traces.</a>
</div>
<div class="result">
  <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fgithub.com%2Fdmaynor%2Fselfstock&amp;rut=def">dmaynor/selfstock</a>
  <a class="result__snippet">The project itself — must never be served.</a>
</div>
<div class="result">
  <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Ffuzzing&amp;rut=ghi">Fuzzing Basics</a>
  <a class="result__snippet">Coverage-guided fuzzing explained.</a>
</div>
</body></html>"""

ARTICLE = """<html><head><title>SMI</title>
<style>body { color: red; }</style>
<script>var secret = "do not extract";</script></head>
<body><h1>State Machine Inference</h1>
<p>Infer the machine from traces.</p>
<p>Second paragraph here.</p></body></html>"""


def fake_http_get(url: str):
    if "duckduckgo.com" in url:
        return 200, "text/html", DDG_HTML
    if url == "https://example.com/state-machines":
        return 200, "text/html", ARTICLE
    if url == "https://example.com/gone":
        return 404, "text/html", "<html><body>not found</body></html>"
    raise OSError(f"no route to {url}")


def _ctx(tmp: str, budget: Budget, web=None) -> LearningContext:
    corpus_dir = Path(tmp) / "corpus"
    corpus_dir.mkdir(exist_ok=True)
    (corpus_dir / "doc.md").write_text("# Doc\n\na local document\n")
    return LearningContext(
        kb=KnowledgeBase(Path(tmp) / "kb.sqlite", HashingEmbedder()),
        corpus=CorpusSearch(corpus_dir),
        box=ExperimentBox(Path(tmp) / "sandbox"),
        budget=budget, web=web)


class BlocklistTests(unittest.TestCase):
    def test_project_surfaces_blocked(self):
        for url in (
            "https://github.com/dmaynor/selfstock",
            "https://github.com/dmaynor/selfstock/blob/main/protocol/holes.json",
            "https://github.com/dmaynor/selfstock/wiki/Home",
            "https://github.com/dmaynor/selfstock.git",
            "https://raw.githubusercontent.com/dmaynor/selfstock/main/README.md",
            "https://raw.githubusercontent.com/dmaynor/selfstock-licensing/main/x.md",
            "https://github.com/dmaynor/selfstock-licensing",
        ):
            self.assertIsNotNone(blocked_reason(url), url)

    def test_other_urls_allowed(self):
        for url in (
            "https://github.com/dmaynor/other-repo",
            "https://github.com/someoneelse/selfstock",
            "https://raw.githubusercontent.com/other/project/main/README.md",
            "https://example.com/state-machines",
            "https://en.wikipedia.org/wiki/Fuzzing",
        ):
            self.assertIsNone(blocked_reason(url), url)


class WebToolTests(unittest.TestCase):
    def setUp(self):
        self.web = WebResearch(http_get=fake_http_get)

    def test_search_parses_and_drops_blocklisted(self):
        hits = self.web.search("state machine inference")
        urls = [h.url for h in hits]
        self.assertEqual(urls, ["https://example.com/state-machines",
                                "https://example.org/fuzzing"])
        self.assertEqual(hits[0].title, "State Machine Inference, Practically")
        self.assertIn("state machine", hits[0].snippet.lower())
        self.assertEqual(len(self.web.refusals), 1)
        refusal = self.web.refusals[0]
        self.assertEqual(refusal["via"], "search")
        self.assertIn("github.com/dmaynor/selfstock", refusal["url"])

    def test_fetch_extracts_readable_text(self):
        text = self.web.fetch("https://example.com/state-machines")
        self.assertIn("State Machine Inference", text)
        self.assertIn("Infer the machine from traces.", text)
        self.assertNotIn("do not extract", text)
        self.assertNotIn("color: red", text)
        self.assertEqual(self.web.fetch_calls, 1)

    def test_fetch_blocklisted_refused_and_recorded(self):
        with self.assertRaises(WebRefused):
            self.web.fetch("https://github.com/dmaynor/selfstock")
        self.assertEqual(self.web.fetch_calls, 0)
        self.assertEqual(len(self.web.refusals), 1)
        self.assertEqual(self.web.refusals[0]["via"], "fetch")

    def test_fetch_http_error(self):
        with self.assertRaises(WebFetchError):
            self.web.fetch("https://example.com/gone")


class WebContextTests(unittest.TestCase):
    def test_web_disabled_rejects(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = _ctx(tmp, Budget())
            self.assertFalse(ctx.web_enabled)
            with self.assertRaises(ValueError):
                ctx.web_search("fuzzing")

    def test_web_budget_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            web = WebResearch(http_get=fake_http_get)
            ctx = _ctx(tmp, Budget(max_web_calls=1), web=web)
            ctx.web_search("state machine inference")
            self.assertEqual(ctx.meter.web_calls, 1)
            with self.assertRaises(BudgetExceeded):
                ctx.web_fetch("https://example.com/state-machines")

    def test_store_web_source_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            web = WebResearch(http_get=fake_http_get)
            ctx = _ctx(tmp, Budget(max_web_calls=10), web=web)
            text = ctx.web_fetch("https://example.com/state-machines")
            ids = ctx.store_web_source(
                text, url="https://example.com/state-machines",
                query="state machine inference")
            self.assertTrue(ids)
            entry = ctx.kb.all_entries()[0]
            self.assertEqual(entry.kind, "source")
            self.assertEqual(entry.source, "https://example.com/state-machines")
            self.assertEqual(entry.query, "state machine inference")

    def test_run_summary_reports_web_and_refusals(self):
        class FakeDriver:
            name = "fake"

            def learn(self, seed_terms, ctx):
                ctx.web_search("state machine inference")
                try:
                    ctx.web_fetch("https://github.com/dmaynor/selfstock")
                except WebRefused:
                    pass

        with tempfile.TemporaryDirectory() as tmp:
            web = WebResearch(http_get=fake_http_get)
            ctx = _ctx(tmp, Budget(max_web_calls=10), web=web)
            summary = run_learning(FakeDriver(), ["fuzzing"], ctx)
            self.assertEqual(summary["web_calls"], 2)
            self.assertTrue(summary["web"]["enabled"])
            self.assertEqual(summary["web"]["search_calls"], 1)
            self.assertEqual(summary["web"]["fetch_calls"], 0)
            vias = sorted(r["via"] for r in summary["web"]["refusals"])
            self.assertEqual(vias, ["fetch", "search"])


class WebDriverTests(unittest.TestCase):
    def test_protocol_states_web_only_when_enabled(self):
        self.assertNotIn("web_search", tool_protocol(False))
        self.assertIn("web_search", tool_protocol(True))
        self.assertIn("unverified", tool_protocol(True))

    def test_driver_web_flow_stores_with_url_provenance(self):
        actions = iter([
            '{"action": "web_search", "query": "state machine inference"}',
            '{"action": "web_fetch", "url": "https://example.com/state-machines"}',
            '{"action": "web_store", "url": "https://example.com/state-machines"}',
            '{"action": "done"}',
        ])
        with tempfile.TemporaryDirectory() as tmp:
            web = WebResearch(http_get=fake_http_get)
            ctx = _ctx(tmp, Budget(max_web_calls=10), web=web)
            driver = LLMDriver(chat_fn=lambda messages: next(actions))
            driver.learn(["state machine inference"], ctx)
            sources = [e for e in ctx.kb.all_entries() if e.kind == "source"]
            self.assertTrue(sources)
            self.assertEqual(sources[0].source,
                             "https://example.com/state-machines")
            self.assertEqual(sources[0].query, "state machine inference")
            self.assertEqual(ctx.meter.web_calls, 2)


if __name__ == "__main__":
    unittest.main()

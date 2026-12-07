"""The agent's tools during the learning phase.

Three tools, deliberately general:

* ``CorpusSearch`` — keyword search over a designated source corpus
  (a directory of documents the host points the agent at). Returns
  ranked document snippets. The corpus is the *environment*, not the
  knowledge base: what the agent keeps from it is the agent's choice.
* ``ExperimentBox`` — run a snippet of Python in a scratch sandbox
  directory with a timeout, so the agent can test, measure, and poke
  at things instead of only reading about them. Stdout/stderr and the
  exit code come back; the agent may then store a note about what it
  found, citing the entries the experiment was based on.
* ``WebResearch`` — keyless web search + page fetch (David,
  2026-12-07): the seed page's craft/method vocabulary is general
  knowledge the local corpus structurally cannot cover, so the agent
  may research it online. Web material is external and unverified;
  it enters the knowledge base only through the store path, carrying
  its URL as provenance. The project's own public surfaces are
  blocklisted (see ``blocked_reason``): the instance's ground truth
  lives in the project's public repositories, and an agent fetching
  its own answer key would void the run — so the host refuses, and
  records every refusal as a run event.

Host-side boundaries (working directory confinement, timeout, no
ambient credentials in the environment) are enforced here, by the
host — never by asking the agent nicely. See DESIGN.md §5.
"""

from __future__ import annotations

import html.parser
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .embeddings import tokenize


@dataclass
class SearchHit:
    doc_id: str
    path: str
    snippet: str
    score: float


class CorpusSearch:
    """Keyword search over a directory of .md / .txt documents."""

    def __init__(self, corpus_dir: str | Path):
        self.corpus_dir = Path(corpus_dir)
        if not self.corpus_dir.is_dir():
            raise FileNotFoundError(f"corpus directory not found: {corpus_dir}")
        self.docs: dict[str, str] = {}
        for p in sorted(self.corpus_dir.rglob("*")):
            if p.suffix in (".md", ".txt") and p.is_file():
                self.docs[p.stem] = p.read_text(encoding="utf-8")
        self.calls = 0

    def search(self, query: str, k: int = 5) -> list[SearchHit]:
        self.calls += 1
        terms = tokenize(query)
        if not terms:
            return []
        hits: list[SearchHit] = []
        for doc_id, text in self.docs.items():
            lowered = text.lower()
            score = sum(lowered.count(t) for t in terms)
            if score <= 0:
                continue
            snippet = _best_snippet(text, terms)
            hits.append(SearchHit(doc_id=doc_id, path=f"{doc_id}", snippet=snippet, score=float(score)))
        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:k]

    def read_doc(self, doc_id: str) -> str:
        return self.docs[doc_id]


def _best_snippet(text: str, terms: list[str], width: int = 700) -> str:
    lowered = text.lower()
    best_pos, best_count = 0, -1
    for match in re.finditer(r"\S+", lowered):
        window = lowered[match.start(): match.start() + width]
        count = sum(window.count(t) for t in terms)
        if count > best_count:
            best_count, best_pos = count, match.start()
    return text[best_pos: best_pos + width].strip()


@dataclass
class ExperimentResult:
    ok: bool
    stdout: str
    stderr: str
    returncode: int


class ExperimentBox:
    """Run Python snippets in a scratch directory, with a timeout."""

    def __init__(self, sandbox_dir: str | Path, timeout_s: int = 20):
        self.sandbox_dir = Path(sandbox_dir)
        self.sandbox_dir.mkdir(parents=True, exist_ok=True)
        self.timeout_s = timeout_s
        self.calls = 0

    def run(self, code: str) -> ExperimentResult:
        self.calls += 1
        script = self.sandbox_dir / f"exp_{self.calls:03d}.py"
        script.write_text(code, encoding="utf-8")
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "HOME": str(self.sandbox_dir),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        try:
            proc = subprocess.run(
                [sys.executable, str(script)],
                cwd=str(self.sandbox_dir),
                env=env,
                capture_output=True,
                text=True,
                timeout=self.timeout_s,
            )
            return ExperimentResult(
                ok=proc.returncode == 0,
                stdout=proc.stdout[-4000:],
                stderr=proc.stderr[-2000:],
                returncode=proc.returncode,
            )
        except subprocess.TimeoutExpired:
            return ExperimentResult(ok=False, stdout="", stderr="timeout", returncode=-1)


# ---------------------------------------------------------------------------
# Web research (David, 2026-12-07)
# ---------------------------------------------------------------------------

@dataclass
class WebHit:
    title: str
    url: str
    snippet: str


class WebRefused(ValueError):
    """The host refused a web access: the URL is one of the project's
    own surfaces (the answer key). A ValueError so the driver's
    existing rejection path returns it as an observation — the agent
    is told, and the refusal is on the run record."""


class WebFetchError(RuntimeError):
    """A web fetch failed (HTTP error, unreachable host, empty page)."""


# The answer-key blocklist. The Lantern instance's ground truth —
# protocol/holes.json and the implementation — is publicly reachable
# in the project's own repositories. Any URL under those repositories
# (including the wiki, which hangs off the selfstock repo path) is
# refused before any byte is fetched, and search results pointing at
# them are dropped. Every refusal is recorded on the tool and lands
# in the run summary: an agent reaching for its own answer key is a
# finding about the agent, not a failure of the tool.
_BLOCKED_HOSTS = ("github.com", "www.github.com",
                  "raw.githubusercontent.com")
_PROJECT_PATHS = ("/dmaynor/selfstock", "/dmaynor/selfstock-licensing")


def blocked_reason(url: str) -> str | None:
    """Why this URL is refused, or None if it is allowed."""
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return "unparseable URL"
    host = (parts.hostname or "").lower()
    if host not in _BLOCKED_HOSTS:
        return None
    path = parts.path.rstrip("/")
    for prefix in _PROJECT_PATHS:
        if (path == prefix or path.startswith(prefix + "/")
                or path.startswith(prefix + ".")):
            return (f"{host}{prefix} is a project surface — the "
                    f"instance's ground truth lives there; fetching "
                    f"your own answer key is refused and recorded")
    return None


def _default_http_get(url: str, timeout_s: float = 25.0):
    """(status, content_type, text) for a GET. Keyless, stdlib only."""
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux) "
                                   "SelfStockWebResearch/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read()
            ctype = resp.headers.get_content_type()
            charset = resp.headers.get_content_charset() or "utf-8"
            return resp.status, ctype, raw.decode(charset, errors="replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read() if exc.fp else b""
        ctype = exc.headers.get_content_type() if exc.headers else ""
        return exc.code, ctype or "", raw.decode("utf-8", errors="replace")


class _DDGParser(html.parser.HTMLParser):
    """Extract results from DuckDuckGo html/lite result pages.

    html endpoint: <a class="result__a" href="...uddg=...">title</a>
    with <a class="result__snippet">snippet</a>; lite endpoint:
    <a class="result-link"> with <td class="result-snippet">. One
    parser handles both shapes; a snippet attaches to the most
    recent result that lacks one.
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results: list[dict] = []
        self._capture: str | None = None
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        classes = (attr.get("class") or "").split()
        if tag == "a" and ("result__a" in classes
                           or "result-link" in classes):
            self._capture, self._href, self._buf = "title", attr.get("href"), []
        elif "result__snippet" in classes or "result-snippet" in classes:
            self._capture, self._buf = "snippet", []

    def handle_data(self, data):
        if self._capture:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if self._capture == "title" and tag == "a":
            url = _ddg_target(self._href or "")
            if url:
                self.results.append(
                    {"title": " ".join("".join(self._buf).split()),
                     "url": url, "snippet": ""})
            self._capture = None
        elif self._capture == "snippet" and tag in ("a", "td"):
            text = " ".join("".join(self._buf).split())
            for r in reversed(self.results):
                if not r["snippet"]:
                    r["snippet"] = text
                    break
            self._capture = None


def _ddg_target(href: str) -> str:
    """DuckDuckGo wraps result links: //duckduckgo.com/l/?uddg=<url>."""
    if href.startswith("//"):
        href = "https:" + href
    try:
        parts = urllib.parse.urlsplit(href)
        qs = urllib.parse.parse_qs(parts.query)
    except ValueError:
        return ""
    if "uddg" in qs:
        return qs["uddg"][0]
    return href if parts.scheme in ("http", "https") else ""


class _TextExtractor(html.parser.HTMLParser):
    """Readable text from a page: character data minus script/style."""

    _SKIP = ("script", "style", "noscript")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self._depth = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._depth += 1
        elif tag in ("p", "div", "li", "br", "h1", "h2", "h3", "h4",
                     "tr") and not self._depth:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._depth:
            self._depth -= 1

    def handle_data(self, data):
        if not self._depth:
            self.parts.append(data)


def extract_text(page: str, content_type: str = "") -> str:
    if "html" not in content_type and "<html" not in page[:512].lower():
        return page
    parser = _TextExtractor()
    parser.feed(page)
    lines = [" ".join(ln.split()) for ln in "".join(parser.parts).splitlines()]
    return "\n".join(ln for ln in lines if ln)


class WebResearch:
    """Web search + page fetch for the learning phase.

    Keyless by construction: DuckDuckGo's public html endpoint for
    search (lite endpoint as fallback), direct urllib fetch for
    pages. ``http_get`` is injectable so the test suite runs with no
    live web. Refusals (blocklist) are recorded in ``self.refusals``
    as run events: {"url", "via", "reason"}.
    """

    SEARCH_URL = "https://html.duckduckgo.com/html/?q="
    SEARCH_URL_FALLBACK = "https://lite.duckduckgo.com/lite/?q="

    def __init__(self, http_get=None, max_page_chars: int = 60000):
        self._http_get = http_get or _default_http_get
        self.max_page_chars = max_page_chars
        self.search_calls = 0
        self.fetch_calls = 0
        self.refusals: list[dict] = []

    def _record_refusal(self, url: str, via: str, reason: str) -> None:
        self.refusals.append({"url": url, "via": via, "reason": reason})

    def search(self, query: str, k: int = 5) -> list[WebHit]:
        self.search_calls += 1
        q = urllib.parse.quote_plus(query)
        hits: list[WebHit] = []
        for base in (self.SEARCH_URL, self.SEARCH_URL_FALLBACK):
            try:
                _status, _ctype, page = self._http_get(base + q)
            except Exception:  # noqa: BLE001 - try the fallback endpoint
                continue
            parser = _DDGParser()
            parser.feed(page)
            hits = [WebHit(title=r["title"], url=r["url"],
                           snippet=r["snippet"]) for r in parser.results]
            if hits:
                break
        kept: list[WebHit] = []
        for hit in hits:
            reason = blocked_reason(hit.url)
            if reason is not None:
                self._record_refusal(hit.url, "search", reason)
                continue
            kept.append(hit)
        return kept[:k]

    def fetch(self, url: str) -> str:
        reason = blocked_reason(url)
        if reason is not None:
            self._record_refusal(url, "fetch", reason)
            raise WebRefused(f"web fetch refused: {reason}: {url}")
        self.fetch_calls += 1
        try:
            status, ctype, page = self._http_get(url)
        except Exception as exc:  # noqa: BLE001 - surface as a fetch error
            raise WebFetchError(f"web fetch failed for {url}: {exc}") from exc
        if status >= 400:
            raise WebFetchError(f"web fetch failed for {url}: HTTP {status}")
        text = extract_text(page, ctype)
        if not text.strip():
            raise WebFetchError(f"web fetch failed for {url}: no readable text")
        return text[: self.max_page_chars]

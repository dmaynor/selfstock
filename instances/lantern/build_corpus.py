#!/usr/bin/env python3
"""Materialise the Lantern instance corpus.

The corpus is the documentation set the experiment is about: the
repo's own Lantern documentation (README.md + docs/) plus the live
project wiki, cloned FRESH from github.com/dmaynor/selfstock.wiki.git
at build time — never the staged copy, so what the agents read is
what a reader of the project would read today.

Both knowledge conditions read this exact set: the handed KB
(condition C, build_rag.py) is encoded from it, and the self-built
instance (condition D) searches it through CorpusSearch. That parity
is the experiment's fairness condition, so the build records every
source file's sha256 and both git HEADs in corpus-manifest.json.

Exclusions, deliberate and recorded:
* docs/modes-plan.md — the internal implementation plan for the
  modes work, not handed documentation (same exclusion as the
  original trial build, with the same rationale).
* The selfstock-licensing repository — a separate product's
  internals. The user-facing docs/licensing-user.md IS included;
  it is part of docs/.

Usage:
    python3 instances/lantern/build_corpus.py [--wiki-dir DIR]

Without --wiki-dir the wiki is cloned into a temp directory. The
corpus output (instances/lantern/corpus/) is a build artefact and
is gitignored; corpus-manifest.json is the committed record.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
WIKI_URL = "https://github.com/dmaynor/selfstock.wiki.git"
EXCLUDED_DOCS = {"modes-plan.md"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git_head(path: Path) -> str:
    out = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def clone_wiki(dest: Path) -> Path:
    subprocess.run(["git", "clone", "-q", WIKI_URL, str(dest)],
                   check=True, env={"GIT_TERMINAL_PROMPT": "0", "PATH": "/usr/bin:/bin"})
    return dest


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wiki-dir", default=None,
                    help="use an existing fresh wiki clone instead of cloning")
    args = ap.parse_args()

    corpus = HERE / "corpus"
    if corpus.exists():
        shutil.rmtree(corpus)
    corpus.mkdir(parents=True)

    entries: list[dict] = []

    def add(src: Path, origin: str, corpus_name: str) -> None:
        dst = corpus / corpus_name
        shutil.copyfile(src, dst)
        entries.append({
            "origin": origin,
            "corpus_file": corpus_name,
            "doc_id": dst.stem,
            "bytes": src.stat().st_size,
            "sha256": sha256(src),
        })

    add(REPO / "README.md", "repo:README.md", "repo-readme.md")
    for f in sorted((REPO / "docs").glob("*.md")):
        if f.name in EXCLUDED_DOCS:
            entries.append({"origin": f"repo:docs/{f.name}",
                            "excluded": "internal implementation plan, "
                                        "not handed documentation"})
            continue
        add(f, f"repo:docs/{f.name}", f"docs-{f.name.lower()}")

    tmp = None
    wiki_dir = Path(args.wiki_dir) if args.wiki_dir else None
    if wiki_dir is None:
        tmp = tempfile.mkdtemp(prefix="selfstock-wiki-",
                               dir=str(Path.home() / "workspace"))
        wiki_dir = clone_wiki(Path(tmp) / "wiki")
    wiki_head = git_head(wiki_dir)
    for f in sorted(wiki_dir.glob("*.md")):
        add(f, f"wiki:{f.name}", f"wiki-{f.name.lower()}")

    manifest = {
        "instance": "lantern",
        "selfstock_head": git_head(REPO),
        "wiki_url": WIKI_URL,
        "wiki_head": wiki_head,
        "sources": entries,
        "documents": sum(1 for e in entries if "corpus_file" in e),
    }
    (HERE / "corpus-manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"corpus: {manifest['documents']} documents -> {corpus}")
    print(f"wiki HEAD {wiki_head}; selfstock HEAD {manifest['selfstock_head']}")
    if tmp:
        shutil.rmtree(tmp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

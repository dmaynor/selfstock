#!/usr/bin/env python3
"""Build condition C's handed knowledge base for the Lantern instance.

Strong RAG, best practice: the full corpus, every chunk a `source`
entry citing its document, embedded with the deterministic
HashingEmbedder so the build is reproducible with no credentials.
No learning, no selection — the whole corpus, handed over.

Chunking follows the established handed-KB build pattern (the
original trial build): paragraph-aligned chunks of ~1200 chars.
The store's chunk_text (600 chars) was tried first and measurably
degraded the baseline: under the hashing embedder, four documented
facts (license activation, feature-not-licensed, the WELCOME mode
announcement, "does not encrypt") fell to retrieval ranks 10–25+
in the 167-chunk build, while the trial chunking keeps the strong
baseline the experiment pre-registers for condition C
("best-practice chunking of the FULL corpus", experiment.py).
The comparison is recorded in rag/manifest.json.

The corpus must have been materialised first (build_corpus.py); its
manifest is read here and cited in rag/manifest.json, so the KB's
provenance chain is: git HEADs + per-file sha256 -> corpus -> chunks
-> this database (whose own sha256 is recorded in the manifest).

Usage:
    python3 instances/lantern/build_corpus.py   # first
    python3 instances/lantern/build_rag.py
"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(REPO / "src"))

from selfstock.embeddings import HashingEmbedder          # noqa: E402
from selfstock.store import KnowledgeBase                 # noqa: E402
from selfstock.tools import CorpusSearch                  # noqa: E402


def chunk_paragraphs(text: str, size: int = 1200) -> list[str]:
    """Paragraph-aligned chunking from the original handed-KB build:
    pack whole paragraphs up to ~size chars; drop fragments of
    <= 40 chars (stubs carry no retrievable fact)."""
    paras = re.split(r"\n\s*\n", text)
    out, cur = [], ""
    for p in paras:
        if len(cur) + len(p) > size and cur:
            out.append(cur)
            cur = ""
        cur += p + "\n\n"
    if cur.strip():
        out.append(cur)
    return [c for c in out if len(c.strip()) > 40]


def main() -> int:
    corpus_dir = HERE / "corpus"
    corpus_manifest = json.loads(
        (HERE / "corpus-manifest.json").read_text(encoding="utf-8"))
    out_dir = HERE / "rag"
    out_dir.mkdir(exist_ok=True)
    db_path = out_dir / "handed-kb.sqlite"
    if db_path.exists():
        db_path.unlink()

    corpus = CorpusSearch(corpus_dir)
    kb = KnowledgeBase(db_path, HashingEmbedder())
    n = 0
    per_doc: dict[str, int] = {}
    for doc_id, text in corpus.docs.items():
        chunks = chunk_paragraphs(text)
        per_doc[doc_id] = len(chunks)
        for chunk in chunks:
            kb.add(chunk, kind="source", source=doc_id, query="host-prefill")
            n += 1
    total = kb.count()
    kb.close()

    manifest = {
        "instance": "lantern",
        "condition": "C_handed_rag",
        "embedder": "HashingEmbedder(dim=256)",
        "chunker": "paragraph-aligned ~1200 chars (trial build pattern); "
                   "store.chunk_text(600) measured worse for documented-fact "
                   "retrieval under the hashing embedder — see docstring",
        "ingest_query": "host-prefill",
        "corpus_manifest": "instances/lantern/corpus-manifest.json",
        "selfstock_head": corpus_manifest["selfstock_head"],
        "wiki_head": corpus_manifest["wiki_head"],
        "documents": len(corpus.docs),
        "chunks": n,
        "kb_entries": total,
        "chunks_per_doc": per_doc,
        "kb_file": "instances/lantern/rag/handed-kb.sqlite",
        "kb_sha256": hashlib.sha256(db_path.read_bytes()).hexdigest(),
        "kb_bytes": db_path.stat().st_size,
    }
    (out_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"handed KB: {total} entries from {len(corpus.docs)} documents "
          f"-> {db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

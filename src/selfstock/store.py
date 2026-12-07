"""Per-agent vector store, backed by sqlite.

One database file per agent. The knowledge base distinguishes entry
types, with different provenance rules — enforced here, in the
store, not by convention:

* ``source`` — retrieved material. Must cite its document (``source``).
* ``experiment`` — raw evidence from an experiment: what was run and
  what was observed. Must record the run (``run``: the code or command)
  and the surface it ran against (``source``).
* ``conclusion`` — a statement the agent draws from evidence. Must cite
  the evidence entries it rests on (``derived_from``: ids of ``source``
  and/or ``experiment`` entries that must already exist in this store).
  A conclusion with no evidence citation is *rejected*.
* ``decomposition`` — the decomposition/gap-analysis artifact: the
  goal broken into classified sub-questions (see learn.py). Its
  ``meta`` carries the goal and the item list.
* ``gap`` — a knowledge gap the documents do not cover, logged as its
  own entry rather than silently absorbed.
* ``verdict`` — the outcome of verifying a documented claim by
  experiment. Must cite its evidence (``derived_from``) and carry
  ``meta`` with the claim entry id and a verdict of ``verified`` or
  ``refuted``.

Entries may carry structured ``meta`` (JSON): experiment entries
record the function they served and the decomposition item they
address; conclusions record the decomposition items they close and
the functions their evidence served.

A knowledge base you cannot audit is a liability, not an asset.
"""

from __future__ import annotations

import json
import math
import sqlite3
import time
from array import array
from dataclasses import dataclass, field
from pathlib import Path

from .embeddings import Embedder

KINDS = ("source", "experiment", "conclusion",
         "decomposition", "gap", "verdict")

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS entries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL CHECK (kind IN ('source', 'experiment', 'conclusion', 'decomposition', 'gap', 'verdict')),
    text        TEXT NOT NULL,
    source      TEXT NOT NULL,
    query       TEXT,
    run         TEXT,
    derived_from TEXT,
    meta        TEXT,
    created_at  REAL NOT NULL,
    embedding   BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_entries_kind ON entries(kind);
"""

SCHEMA = _CREATE_TABLE


@dataclass
class Entry:
    id: int
    kind: str
    text: str
    source: str
    query: str | None = None
    run: str | None = None
    derived_from: list[int] = field(default_factory=list)
    meta: dict = field(default_factory=dict)
    score: float = 0.0


class KnowledgeBase:
    def __init__(self, path: str | Path, embedder: Embedder):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.embedder = embedder
        self.db = sqlite3.connect(str(self.path))
        self.db.executescript(SCHEMA)
        self.db.commit()
        self._migrate()

    def _migrate(self) -> None:
        """Bring a pre-decomposition KB up to the current schema.

        Older knowledge bases (the preserved run artefacts) have a
        kind CHECK limited to the original three kinds and no meta
        column. The CHECK cannot be altered in place, so the table
        is rebuilt with rows — ids and embeddings included — copied
        across verbatim. A current-schema database is untouched.
        """
        row = self.db.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='entries'"
        ).fetchone()
        if row is None:
            return
        table_sql = row[0] or ""
        cols = [r[1] for r in self.db.execute("PRAGMA table_info(entries)")]
        if "decomposition" in table_sql and "meta" in cols:
            return
        has_meta = "meta" in cols
        create_table = _CREATE_TABLE.replace("IF NOT EXISTS ", "")
        create_table = create_table.split("CREATE INDEX")[0]
        self.db.executescript("""
            ALTER TABLE entries RENAME TO entries_old;
            %s;
            INSERT INTO entries (id, kind, text, source, query, run,
                                 derived_from, meta, created_at, embedding)
            SELECT id, kind, text, source, query, run, derived_from,
                   %s, created_at, embedding FROM entries_old;
            DROP TABLE entries_old;
            CREATE INDEX IF NOT EXISTS idx_entries_kind ON entries(kind);
        """ % (create_table, "meta" if has_meta else "NULL"))
        self.db.commit()

    # -- writing ---------------------------------------------------------
    def add(
        self,
        text: str,
        *,
        kind: str = "source",
        source: str,
        query: str | None = None,
        run: str | None = None,
        derived_from: list[int] | None = None,
        meta: dict | None = None,
    ) -> int:
        if kind not in KINDS:
            raise ValueError(f"unknown entry kind: {kind!r}")
        if not source:
            raise ValueError("provenance required: 'source' must be non-empty")
        if kind == "experiment" and not run:
            raise ValueError(
                "provenance required: experiment entries must record what was run ('run')"
            )
        if kind == "conclusion":
            if not derived_from:
                raise ValueError(
                    "unverified conclusion rejected: conclusions must cite evidence "
                    "entries via derived_from"
                )
            missing = [i for i in derived_from if not self._exists(i)]
            if missing:
                raise ValueError(
                    f"conclusion cites evidence entries that do not exist: {missing}"
                )
        if kind == "verdict":
            if not derived_from:
                raise ValueError(
                    "verdict rejected: verdicts must cite the evidence "
                    "entries they rest on via derived_from"
                )
            missing = [i for i in derived_from if not self._exists(i)]
            if missing:
                raise ValueError(
                    f"verdict cites evidence entries that do not exist: {missing}"
                )
            verdict = (meta or {}).get("verdict")
            if verdict not in ("verified", "refuted"):
                raise ValueError(
                    f"verdict rejected: meta['verdict'] must be 'verified' or "
                    f"'refuted', got {verdict!r}"
                )
            claim = (meta or {}).get("claim")
            if claim is None or not self._exists(int(claim)):
                raise ValueError(
                    "verdict rejected: meta['claim'] must name the existing "
                    "entry whose claim was tested"
                )
        vec = self.embedder.embed(text)
        cur = self.db.execute(
            "INSERT INTO entries (kind, text, source, query, run, derived_from, meta, created_at, embedding)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                kind,
                text,
                source,
                query,
                run,
                json.dumps(derived_from or []),
                json.dumps(meta or {}),
                time.time(),
                vec.tobytes(),
            ),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def _exists(self, entry_id: int) -> bool:
        row = self.db.execute("SELECT 1 FROM entries WHERE id = ?", (entry_id,)).fetchone()
        return row is not None

    def exists(self, entry_id: int) -> bool:
        return self._exists(entry_id)

    # -- reading ---------------------------------------------------------
    def search(self, query_text: str, k: int = 5, kinds: tuple[str, ...] | None = None) -> list[Entry]:
        qvec = self.embedder.embed(query_text)
        sql = "SELECT id, kind, text, source, query, run, derived_from, meta, embedding FROM entries"
        params: tuple = ()
        if kinds:
            sql += " WHERE kind IN (%s)" % ",".join("?" * len(kinds))
            params = kinds
        rows = self.db.execute(sql, params).fetchall()
        scored: list[Entry] = []
        for rid, kind, text, source, query, run, derived, meta, blob in rows:
            vec = array("f")
            vec.frombytes(blob)
            entry = Entry(
                id=rid, kind=kind, text=text, source=source, query=query, run=run,
                derived_from=json.loads(derived or "[]"),
                meta=json.loads(meta or "{}"), score=_cosine(qvec, vec),
            )
            # Conclusions are the agent's distilled knowledge: when one is
            # relevant, it should be able to surface ahead of raw chunks.
            if kind == "conclusion":
                entry.score *= 1.05
            scored.append(entry)
        scored.sort(key=lambda e: e.score, reverse=True)
        return scored[:k]

    def count(self) -> int:
        return int(self.db.execute("SELECT COUNT(*) FROM entries").fetchone()[0])

    def count_by_kind(self) -> dict[str, int]:
        rows = self.db.execute("SELECT kind, COUNT(*) FROM entries GROUP BY kind").fetchall()
        return {k: int(v) for k, v in rows}

    def all_entries(self) -> list[Entry]:
        rows = self.db.execute(
            "SELECT id, kind, text, source, query, run, derived_from, meta FROM entries ORDER BY id"
        ).fetchall()
        return [
            Entry(id=r[0], kind=r[1], text=r[2], source=r[3], query=r[4], run=r[5],
                  derived_from=json.loads(r[6] or "[]"),
                  meta=json.loads(r[7] or "{}"))
            for r in rows
        ]

    def close(self) -> None:
        self.db.close()


def _cosine(a: array, b: array) -> float:
    if len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def chunk_text(text: str, max_chars: int = 600) -> list[str]:
    """Split a document into paragraph-aligned chunks of <= max_chars."""
    chunks: list[str] = []
    current = ""
    for para in text.split("\n\n"):
        para = para.strip()
        if not para:
            continue
        if current and len(current) + len(para) + 2 > max_chars:
            chunks.append(current)
            current = para
        else:
            current = (current + "\n\n" + para) if current else para
        while len(current) > max_chars:
            cut = current.rfind(". ", 0, max_chars)
            cut = cut + 1 if cut > 0 else max_chars
            chunks.append(current[:cut].strip())
            current = current[cut:].strip()
    if current:
        chunks.append(current)
    return chunks

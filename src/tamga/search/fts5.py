"""SQLite FTS5 search provider: full text (BM25), identifier keys and trigram partial matching.

Layer: search. Implements :class:`tamga.core.search.SearchProvider`; nothing FTS5-specific leaves
this module (scores leave only as ``provider_score``). One database file per platform package
(``.index/search.sqlite``). Tables:

| Table | Content |
|---|---|
| ``chunks`` | chunk metadata, text, captions (plain table, ``rid`` = row id) |
| ``chunk_text`` | FTS5, ``unicode61`` tokenizer, BM25 ranking over text and section title |
| ``idents`` | identifier key table: original spelling, normalized key, vendor-prefix-stripped key, placeholder flag, occurrences, *defines* flag (B-tree indexes, underscores never split) |
| ``ident_tri`` | FTS5 with the ``trigram`` tokenizer over normalized keys, for partial identifiers; disabled with a warning when the SQLite build lacks ``trigram`` |

Query flow: :func:`~tamga.search.query.split_query` separates identifier candidates from words.
Each identifier term is looked up in the key table (exact, normalized, prefix-stripped, placeholder
patterns, source-defined aliases), then partial candidates come from the trigram table, contiguous
token runs of the term and bracket/number index spellings. Every candidate is classified with
:func:`tamga.core.identifiers.match_identifier`, so tiers and kinds follow the Core rules exactly.
One provider rule is added: a reverse partial match that falls entirely inside the query's
package-declared vendor prefix (``REG_BLK_X`` vs ``BLK``) is dropped, because the prefix is a
naming convention, not part of the name.
Words (and weak identifiers) are searched with BM25. In a natural-language query (two or more
non-identifier words, :func:`~tamga.search.query.is_natural_language`) words are not promoted to
identifiers by a known key, and an upper-case word reaches the identifier layers only when some chunk
defines it; otherwise ``Data FIFO Word Format`` would rank every chunk naming a field ``DATA`` above the
section that BM25 finds. Hits are ordered by tier, kind, occurrences
and document order; a chunk appears once at its best tier. The *defines* flag is reported on the
hit (``defines_identifier``) but not used for ordering here: the fusion layer applies definition
priority and marks it as a heuristic. It is used only when the hit list is cut at ``limit``: a
defining chunk is never dropped in favour of a chunk of the same tier that only mentions the name.
Superseded revisions are hidden unless a revision filter is given (:class:`~tamga.search.revisions.RevisionIndex`).

``upsert`` is idempotent on ``chunk_id`` (a re-indexed chunk replaces its rows);
``delete_by_source_hash`` removes the chunks of a replaced file.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tamga.core.documents import DocumentChunk
from tamga.core.enums import MATCH_KIND_SUBRANK, MATCH_KIND_TIER, MATCH_TIER_RANK, MatchKind, MatchTier, SourceKind
from tamga.core.identifiers import (
    NO_RULES,
    AliasTable,
    IdentifierAlias,
    IdentifierRules,
    match_identifier,
    normalize,
    strip_prefix,
)
from tamga.core.lookup_policy import RESULT_KINDS
from tamga.core.provenance import DocumentProvenance, PdfPageRange, PrintedPageRange
from tamga.core.search import (
    ProviderCapability,
    ProviderHealth,
    ProviderHit,
    SearchFilters,
    UpsertReport,
)
from tamga.search.fts5_probe import Fts5Probe, probe_fts5
from tamga.search.query import QueryTerm, TermKind, fts_words, is_natural_language, split_query
from tamga.search.revisions import RevisionIndex
from tamga.sources.documents.text import count_occurrences

PROVIDER_ID = "fts5"
TRIGRAM_DISABLED_WARNING = "SQLite FTS5 has no trigram tokenizer; partial identifier search is disabled"
_CAPTION = re.compile(r"^\s*(Table|Figure)\s+(\d+(?:[-.]\d+)*)\b", re.I)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS chunks(
    rid INTEGER PRIMARY KEY,
    chunk_id TEXT UNIQUE NOT NULL,
    package_id TEXT NOT NULL,
    device_id TEXT,
    doc_id TEXT NOT NULL,
    doc_kind TEXT NOT NULL,
    revision TEXT,
    source_file TEXT NOT NULL,
    source_hash TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    pdf_start INTEGER NOT NULL,
    pdf_end INTEGER NOT NULL,
    printed_start TEXT,
    printed_end TEXT,
    section_number TEXT,
    section_title TEXT,
    tables TEXT NOT NULL,
    figures TEXT NOT NULL,
    captions TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS chunks_hash ON chunks(source_hash);
CREATE INDEX IF NOT EXISTS chunks_doc ON chunks(doc_id, revision);
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_text USING fts5(text, section_title, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS idents(
    rid INTEGER PRIMARY KEY,
    chunk_rid INTEGER NOT NULL,
    original TEXT NOT NULL,
    key TEXT NOT NULL,
    stripped_key TEXT,
    is_pattern INTEGER NOT NULL,
    occurrences INTEGER NOT NULL,
    defines INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idents_key ON idents(key);
CREATE INDEX IF NOT EXISTS idents_stripped ON idents(stripped_key);
CREATE INDEX IF NOT EXISTS idents_chunk ON idents(chunk_rid);
"""
_TRIGRAM_SCHEMA = "CREATE VIRTUAL TABLE IF NOT EXISTS ident_tri USING fts5(key, tokenize='trigram')"


@dataclass
class _ChunkHit:
    rid: int
    tier: MatchTier
    kind: MatchKind | None
    occurrences: int = 0
    defines: bool = False
    matched: set[str] = field(default_factory=set)
    score: float = 0.0


def _rank(kind: MatchKind) -> tuple[int, int]:
    return MATCH_TIER_RANK[MATCH_KIND_TIER[kind]], MATCH_KIND_SUBRANK[kind]


class Fts5SearchProvider:
    """SearchProvider over one SQLite database (see module docstring)."""

    def __init__(
        self,
        db_path: Path | str = ":memory:",
        *,
        provider_id: str = PROVIDER_ID,
        rules: IdentifierRules = NO_RULES,
        aliases: Sequence[IdentifierAlias] = (),
        revisions: RevisionIndex | None = None,
        latest_only: bool = True,
        probe: Callable[[], Fts5Probe] = probe_fts5,
        create: bool = True,
    ) -> None:
        self._path = str(db_path)
        self._id = provider_id
        self._rules = rules
        self._alias_list = list(aliases)
        self._aliases = AliasTable(aliases, rules)
        self._revisions = revisions or RevisionIndex()
        self._latest_only = latest_only
        self._probe = probe()
        self._create = create
        self._con: sqlite3.Connection | None = None
        self._trigram = False
        self._error: str | None = None if self._probe.fts5 else (self._probe.error or "FTS5 is not available")

    # -- infrastructure -------------------------------------------------------------------------
    @property
    def provider_id(self) -> str:
        """Stable id of this provider instance."""
        return self._id

    def capabilities(self) -> frozenset[ProviderCapability]:
        """Lexical (BM25), identifier and phrase search."""
        return frozenset({ProviderCapability.LEXICAL, ProviderCapability.IDENTIFIER, ProviderCapability.PHRASE})

    def _db(self) -> sqlite3.Connection:
        if self._con is not None:
            return self._con
        if self._error is not None:
            raise RuntimeError(self._error)
        if not self._create and self._path != ":memory:" and not Path(self._path).is_file():
            self._error = f"no index at {self._path}; run platform reindex"
            raise RuntimeError(self._error)
        con = sqlite3.connect(self._path)
        try:
            con.executescript(_SCHEMA)
            if self._probe.trigram:
                try:
                    con.execute(_TRIGRAM_SCHEMA)
                    self._trigram = True
                except sqlite3.Error:
                    self._trigram = False
            con.commit()
        except sqlite3.Error as exc:
            con.close()
            self._error = f"cannot open index {self._path}: {exc}"
            raise RuntimeError(self._error) from exc
        self._con = con
        return con

    def health(self) -> ProviderHealth:
        """Available when FTS5 works and the index database opens."""
        try:
            self._db()
        except RuntimeError as exc:
            return ProviderHealth(provider_id=self._id, available=False, reason=str(exc))
        return ProviderHealth(provider_id=self._id, available=True, warnings=self.warnings())

    @property
    def revisions(self) -> RevisionIndex:
        """The ``supersedes`` view this provider hides superseded revisions with."""
        return self._revisions

    @property
    def partial_enabled(self) -> bool:
        """True when the trigram layer is active."""
        self._db()
        return self._trigram

    def warnings(self) -> list[str]:
        """Degradations of this provider (e.g. no trigram tokenizer)."""
        try:
            self._db()
        except RuntimeError:
            return []
        return [] if self._trigram else [TRIGRAM_DISABLED_WARNING]

    def close(self) -> None:
        """Close the database connection."""
        if self._con is not None:
            self._con.close()
            self._con = None

    # -- writing --------------------------------------------------------------------------------
    def _delete_rids(self, con: sqlite3.Connection, rids: list[int]) -> None:
        for rid in rids:
            ident_rids = [r for (r,) in con.execute("SELECT rid FROM idents WHERE chunk_rid = ?", (rid,))]
            if self._trigram:
                con.executemany("DELETE FROM ident_tri WHERE rowid = ?", [(r,) for r in ident_rids])
            con.execute("DELETE FROM idents WHERE chunk_rid = ?", (rid,))
            con.execute("DELETE FROM chunk_text WHERE rowid = ?", (rid,))
            con.execute("DELETE FROM chunks WHERE rid = ?", (rid,))

    def _ident_rows(self, chunk: DocumentChunk) -> list[tuple[str, str, str | None, int, int, int]]:
        defined = set(chunk.defined_identifiers)
        rows: list[tuple[str, str, str | None, int, int, int]] = []
        for ident in dict.fromkeys(chunk.identifiers):
            n = normalize(ident, self._rules.placeholder_tokens)
            stripped = strip_prefix(n, self._rules.vendor_prefixes)
            occurrences = max(count_occurrences(chunk.text, ident), 1)
            rows.append(
                (
                    ident,
                    n.key,
                    stripped.key if stripped is not None else None,
                    int(n.pattern is not None),
                    occurrences,
                    int(ident in defined),
                )
            )
        return rows

    def upsert(self, chunks: Sequence[DocumentChunk]) -> UpsertReport:
        """Insert or replace chunks by ``chunk_id`` (idempotent)."""
        con = self._db()
        inserted = updated = 0
        with con:
            for c in chunks:
                old = [r for (r,) in con.execute("SELECT rid FROM chunks WHERE chunk_id = ?", (c.chunk_id,))]
                if old:
                    self._delete_rids(con, old)
                    updated += 1
                else:
                    inserted += 1
                captions = [ln.strip() for ln in c.text.splitlines() if _CAPTION.match(ln)]
                cur = con.execute(
                    "INSERT INTO chunks(chunk_id, package_id, device_id, doc_id, doc_kind, revision, source_file,"
                    " source_hash, ordinal, pdf_start, pdf_end, printed_start, printed_end, section_number,"
                    " section_title, tables, figures, captions, text) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        c.chunk_id,
                        c.package_id,
                        c.device_id,
                        c.doc_id,
                        c.doc_kind.value,
                        c.revision,
                        c.source_file,
                        c.source_hash,
                        c.ordinal,
                        c.pdf_pages.start,
                        c.pdf_pages.end,
                        c.printed_pages.start if c.printed_pages else None,
                        c.printed_pages.end if c.printed_pages else None,
                        c.section_number,
                        c.section_title,
                        json.dumps(c.tables),
                        json.dumps(c.figures),
                        json.dumps(captions),
                        c.text,
                    ),
                )
                rid = int(cur.lastrowid or 0)
                con.execute(
                    "INSERT INTO chunk_text(rowid, text, section_title) VALUES (?,?,?)",
                    (rid, c.text, c.section_title or ""),
                )
                for row in self._ident_rows(c):
                    icur = con.execute(
                        "INSERT INTO idents(chunk_rid, original, key, stripped_key, is_pattern, occurrences, defines)"
                        " VALUES (?,?,?,?,?,?,?)",
                        (rid, *row),
                    )
                    if self._trigram:
                        con.execute("INSERT INTO ident_tri(rowid, key) VALUES (?,?)", (icur.lastrowid, row[1]))
        return UpsertReport(inserted=inserted, updated=updated)

    def delete_document(self, doc_id: str, revision: str | None = None) -> int:
        """Remove a document's chunks (all revisions when ``revision`` is None)."""
        con = self._db()
        if revision is None:
            rids = [r for (r,) in con.execute("SELECT rid FROM chunks WHERE doc_id = ?", (doc_id,))]
        else:
            rids = [
                r
                for (r,) in con.execute("SELECT rid FROM chunks WHERE doc_id = ? AND revision = ?", (doc_id, revision))
            ]
        with con:
            self._delete_rids(con, rids)
        return len(rids)

    def delete_by_source_hash(self, source_hash: str) -> int:
        """Remove the chunks produced from a file with ``source_hash``."""
        con = self._db()
        rids = [r for (r,) in con.execute("SELECT rid FROM chunks WHERE source_hash = ?", (source_hash,))]
        with con:
            self._delete_rids(con, rids)
        return len(rids)

    # -- reading --------------------------------------------------------------------------------
    def _filter_sql(self, f: SearchFilters, alias: str = "c") -> tuple[str, list[Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        for column, value in (
            ("package_id", f.package_id),
            ("device_id", f.device_id),
            ("doc_kind", f.doc_kind.value if f.doc_kind else None),
            ("doc_id", f.doc_id),
            ("revision", f.revision),
            ("source_file", f.source_file),
        ):
            if value is not None:
                clauses.append(f"{alias}.{column} = ?")
                params.append(value)
        if f.section is not None:
            clauses.append(
                f"({alias}.section_number = ? OR {alias}.section_number LIKE ? ESCAPE '\\'"
                f" OR lower({alias}.section_title) = lower(?))"
            )
            escaped = f.section.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            params += [f.section, escaped + ".%", f.section]
        if f.revision is None and self._latest_only:
            for doc_id, rev in sorted(self._revisions.superseded):
                clauses.append(f"NOT ({alias}.doc_id = ? AND {alias}.revision IS ?)")
                params += [doc_id, rev]
        return (" AND ".join(clauses) or "1"), params

    def _known_key(self, con: sqlite3.Connection, text: str) -> bool:
        n = normalize(text, self._rules.placeholder_tokens)
        row = con.execute("SELECT 1 FROM idents WHERE key = ? OR stripped_key = ? LIMIT 1", (n.key, n.key)).fetchone()
        return row is not None

    def _defined_key(self, con: sqlite3.Connection, text: str) -> bool:
        n = normalize(text, self._rules.placeholder_tokens)
        row = con.execute(
            "SELECT 1 FROM idents WHERE defines = 1 AND (key = ? OR stripped_key = ?) LIMIT 1", (n.key, n.key)
        ).fetchone()
        return row is not None

    def _candidate_rows(self, con: sqlite3.Connection, term: str, where: str, params: list[Any]) -> list[sqlite3.Row]:
        n = normalize(term, self._rules.placeholder_tokens)
        keys = {n.key}
        stripped = strip_prefix(n, self._rules.vendor_prefixes)
        if stripped is not None:
            keys.add(stripped.key)
        for a in self._aliases_for(keys):
            keys.add(normalize(a, self._rules.placeholder_tokens).key)
        partial_keys: set[str] = set()
        tri_rids: set[int] = set()
        like: list[str] = []
        if self._trigram:
            for k in list(keys):
                toks = k.split("_")
                for i in range(len(toks)):
                    for j in range(i + 1, len(toks) + 1):
                        if (i, j) != (0, len(toks)):
                            partial_keys.add("_".join(toks[i:j]))
                partial_keys.update(_index_spellings(k))
                if len(k) >= 3:
                    q = '"' + k.replace('"', '""') + '"'
                    tri_rids.update(
                        r for (r,) in con.execute("SELECT rowid FROM ident_tri WHERE ident_tri MATCH ?", (q,))
                    )
                for tok in toks:
                    m = re.fullmatch(r"([A-Z]+)_?\d+", tok)
                    if m:
                        like.append(m.group(1) + "[%")
        if n.pattern is not None:
            like.append(re.sub(r"\{[a-z]+\}", "%", n.key))
        all_keys = sorted(keys | partial_keys)
        marks = ",".join("?" * len(all_keys))
        sql = (
            "SELECT i.*, c.doc_id, c.revision, c.ordinal FROM idents i JOIN chunks c ON c.rid = i.chunk_rid WHERE "
            f"({where}) AND (i.key IN ({marks}) OR i.stripped_key IN ({marks}) OR i.is_pattern = 1"
        )
        args: list[Any] = [*params, *all_keys, *all_keys]
        for pat in like:
            sql += " OR i.key LIKE ?"
            args.append(pat)
        if tri_rids:
            sql += f" OR i.rid IN ({','.join(str(r) for r in sorted(tri_rids))})"
        sql += ")"
        return list(con.execute(sql, args))

    def _inside_prefix(self, query: str, candidate: str) -> bool:
        """True when ``candidate`` matches only tokens of the query's vendor prefix.

        ``REG_BLK_NAME`` contains the block ``BLK`` only because of the package's naming
        convention (rule 2); such a reverse partial match says nothing about ``NAME``.
        """
        q = normalize(query, self._rules.placeholder_tokens)
        stripped = strip_prefix(q, self._rules.vendor_prefixes)
        if stripped is None:
            return False
        prefix = q.tokens[: len(q.tokens) - len(stripped.tokens)]
        c = normalize(candidate, self._rules.placeholder_tokens).tokens
        return any(prefix[i : i + len(c)] == c for i in range(len(prefix) - len(c) + 1))

    def _aliases_for(self, keys: set[str]) -> list[str]:
        """Other spellings that a source-defined alias links to one of ``keys``."""
        out: list[str] = []
        for a in self._alias_list:
            pair = {
                normalize(a.alias, self._rules.placeholder_tokens).key,
                normalize(a.canonical, self._rules.placeholder_tokens).key,
            }
            if pair & keys:
                out.extend(pair - keys)
        return out

    def _identifier_hits(
        self, con: sqlite3.Connection, terms: list[QueryTerm], where: str, params: list[Any]
    ) -> dict[int, _ChunkHit]:
        hits: dict[int, _ChunkHit] = {}
        for term in terms:
            for row in self._candidate_rows(con, term.text, where, params):
                m = match_identifier(term.text, row["original"], self._rules, self._aliases)
                if m is None:
                    continue
                if m.kind not in RESULT_KINDS and not self._trigram:
                    continue
                if m.kind is MatchKind.PARTIAL_REVERSE and self._inside_prefix(term.text, row["original"]):
                    continue
                rid = int(row["chunk_rid"])
                rank = _rank(m.kind)
                best = hits.get(rid)
                if best is None or best.kind is None or rank > _rank(best.kind):
                    hits[rid] = best = _ChunkHit(rid=rid, tier=m.tier, kind=m.kind)
                if best.kind is not None and rank == _rank(best.kind):
                    best.occurrences += int(row["occurrences"])
                    best.defines = best.defines or bool(row["defines"])
                    best.matched.add(row["original"])
        return hits

    def search(self, query: str, filters: SearchFilters, limit: int) -> list[ProviderHit]:
        """Identifier layers first, then BM25 for the remaining words (see module docstring)."""
        con = self._db()
        con.row_factory = sqlite3.Row
        where, params = self._filter_sql(filters)
        terms = split_query(query, self._rules)
        if is_natural_language(terms):
            # In a sentence, a word is a word: no promotion by a known key ("Data" ≠ field DATA), and an
            # upper-case word is an identifier only when some chunk defines it (a register name yes, FIFO no).
            terms = [
                QueryTerm(t.text, TermKind.WORD)
                if t.kind is TermKind.WEAK and not self._defined_key(con, t.text)
                else t
                for t in terms
            ]
        else:
            terms = [
                QueryTerm(t.text, TermKind.WEAK) if t.kind is TermKind.WORD and self._known_key(con, t.text) else t
                for t in terms
            ]
        ident_terms = [t for t in terms if t.kind is not TermKind.WORD]
        hits = self._identifier_hits(con, ident_terms, where, params)
        rows = {r["rid"]: r for r in self._rows(con, hits.keys())}
        ordered = sorted(
            hits.values(),
            key=lambda h: (
                -MATCH_TIER_RANK[h.tier],
                -(MATCH_KIND_SUBRANK[h.kind] if h.kind else 0),
                -h.occurrences,
                rows[h.rid]["doc_id"],
                rows[h.rid]["revision"] or "",
                rows[h.rid]["ordinal"],
            ),
        )
        for h in ordered:
            h.score = float(h.occurrences)
        expr = fts_words(terms)
        lexical: list[_ChunkHit] = []
        if expr is not None:
            sql = (
                "SELECT c.rid AS rid, bm25(chunk_text, 1.0, 2.0) AS score FROM chunk_text JOIN chunks c"
                f" ON c.rid = chunk_text.rowid WHERE chunk_text MATCH ? AND ({where}) ORDER BY score LIMIT ?"
            )
            for r in con.execute(sql, [expr, *params, limit + len(hits)]):
                if r["rid"] in hits:
                    continue
                lexical.append(_ChunkHit(rid=r["rid"], tier=MatchTier.LEXICAL, kind=None, score=-float(r["score"])))
            rows.update({r["rid"]: r for r in self._rows(con, [h.rid for h in lexical])})
        out: list[ProviderHit] = []
        for rank, h in enumerate(_keep_definitions([*ordered, *lexical], limit), start=1):
            out.append(
                ProviderHit(
                    provider_id=self._id,
                    provider_score=h.score,
                    provider_rank=rank,
                    match_tier=h.tier,
                    match_kind=h.kind,
                    chunk_id=rows[h.rid]["chunk_id"],
                    provenance=self._provenance(rows[h.rid], h.matched),
                    defines_identifier=h.defines,
                )
            )
        return out

    def _rows(self, con: sqlite3.Connection, rids: Iterable[int]) -> list[sqlite3.Row]:
        ids = sorted(set(rids))
        if not ids:
            return []
        return list(con.execute(f"SELECT * FROM chunks WHERE rid IN ({','.join(str(i) for i in ids)})"))

    def _provenance(self, row: sqlite3.Row, matched: set[str]) -> DocumentProvenance:
        tables: list[str] = json.loads(row["tables"])
        figures: list[str] = json.loads(row["figures"])
        captions: list[str] = json.loads(row["captions"])
        table = tables[0] if tables else None
        for cap in captions:
            m = _CAPTION.match(cap)
            if m and m.group(1).lower() == "table" and any(name in cap for name in matched):
                table = m.group(2)
                break
        printed = None
        if row["printed_start"] and row["printed_end"]:
            printed = PrintedPageRange(start=row["printed_start"], end=row["printed_end"])
        return DocumentProvenance(
            source_kind=SourceKind(row["doc_kind"]),
            file=row["source_file"],
            source_hash=row["source_hash"],
            doc_id=row["doc_id"],
            revision=row["revision"],
            pdf_pages=PdfPageRange(start=row["pdf_start"], end=row["pdf_end"]),
            printed_pages=printed,
            section=row["section_number"],
            table=table,
            figure=figures[0] if figures else None,
        )

    # -- extras used by the CLI and conformance checks ------------------------------------------
    def chunk_text(self, chunk_id: str) -> str | None:
        """Stored text of a chunk."""
        row = self._db().execute("SELECT text FROM chunks WHERE chunk_id = ?", (chunk_id,)).fetchone()
        return None if row is None else str(row[0])

    def visible_chunks(self, filters: SearchFilters) -> list[tuple[str, str, DocumentProvenance, list[str]]]:
        """(chunk id, text, citation, identifiers the chunk defines) of every visible chunk, in document order."""
        con = self._db()
        con.row_factory = sqlite3.Row
        where, params = self._filter_sql(filters)
        rows = list(
            con.execute(f"SELECT c.* FROM chunks c WHERE {where} ORDER BY c.doc_id, c.revision, c.ordinal", params)
        )
        defined: dict[int, list[str]] = {}
        for r in con.execute("SELECT chunk_rid, original FROM idents WHERE defines = 1 ORDER BY rid"):
            defined.setdefault(int(r["chunk_rid"]), []).append(str(r["original"]))
        return [(r["chunk_id"], r["text"], self._provenance(r, set()), defined.get(int(r["rid"]), [])) for r in rows]

    def known_identifiers(self, filters: SearchFilters) -> list[str]:
        """Every identifier spelling in the visible chunks."""
        con = self._db()
        con.row_factory = None
        where, params = self._filter_sql(filters)
        sql = f"SELECT DISTINCT i.original FROM idents i JOIN chunks c ON c.rid = i.chunk_rid WHERE {where}"
        return sorted(str(r[0]) for r in con.execute(sql, params))

    def revisions_by_document(self, filters: SearchFilters) -> dict[str, set[str | None]]:
        """Indexed revisions per document under ``filters`` (ignoring the latest-only rule)."""
        con = self._db()
        con.row_factory = None
        f = filters.model_copy(update={"revision": None})
        saved, self._latest_only = self._latest_only, False
        try:
            where, params = self._filter_sql(f)
        finally:
            self._latest_only = saved
        out: dict[str, set[str | None]] = {}
        for doc_id, rev in con.execute(f"SELECT DISTINCT c.doc_id, c.revision FROM chunks c WHERE {where}", params):
            out.setdefault(str(doc_id), set()).add(rev)
        return out

    def defined_identifiers(self, filters: SearchFilters | None = None) -> list[tuple[str, DocumentProvenance]]:
        """Identifiers some visible chunk appears to define (superseded revisions hidden), first citation each."""
        con = self._db()
        con.row_factory = sqlite3.Row
        out: dict[str, DocumentProvenance] = {}
        where, params = self._filter_sql(filters or SearchFilters())
        sql = (
            "SELECT i.original AS original, c.* FROM idents i JOIN chunks c ON c.rid = i.chunk_rid"
            f" WHERE i.defines = 1 AND ({where}) ORDER BY c.doc_id, c.revision, c.ordinal"
        )
        for row in con.execute(sql, params):
            out.setdefault(row["original"], self._provenance(row, {row["original"]}))
        return sorted(out.items())

    def chunk_count(self) -> int:
        """Number of stored chunks."""
        return int(self._db().execute("SELECT count(*) FROM chunks").fetchone()[0])

    def indexed_hashes(self) -> set[str]:
        """Source hashes that have chunks in the index."""
        return {str(r[0]) for r in self._db().execute("SELECT DISTINCT source_hash FROM chunks")}


def _keep_definitions(hits: list[_ChunkHit], limit: int) -> list[_ChunkHit]:
    """The first ``limit`` hits, never cutting a defining chunk for a mere mention.

    A chunk defining the identifier is kept before one that only mentions it in the same tier. The order stays the provider's (tier, kind, occurrences);
    moving definitions first is left to the fusion layer, which marks it as a heuristic.
    """
    if len(hits) <= limit:
        return hits

    def key(item: tuple[int, _ChunkHit]) -> tuple[int, int, int, int]:
        pos, h = item
        sub = MATCH_KIND_SUBRANK[h.kind] if h.kind else 0
        return (-MATCH_TIER_RANK[h.tier], -sub, 0 if h.defines else 1, pos)

    chosen = sorted(enumerate(hits), key=key)[:limit]
    return [h for _, h in sorted(chosen, key=lambda item: item[0])]


def _index_spellings(key: str) -> set[str]:
    """Numbered spellings of bracket-indexed tokens (rule 7 neighbours), e.g. ``X[1]`` → ``X0 X1 X2 X_1``."""
    out: set[str] = set()
    toks = key.split("_")
    for i, tok in enumerate(toks):
        m = re.fullmatch(r"(.+)\[(\d+)\]", tok)
        if m is None:
            continue
        n = int(m.group(2))
        for k in {max(n - 1, 0), n, n + 1}:
            for spelled in (f"{m.group(1)}{k}", f"{m.group(1)}_{k}"):
                out.add("_".join([*toks[:i], spelled, *toks[i + 1 :]]))
    return out

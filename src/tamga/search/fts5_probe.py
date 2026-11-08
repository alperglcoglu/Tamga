"""SQLite FTS5 capability probe (moved here from the Core config loader).

Layer: search. FTS5 support is tested by creating and querying a real in-memory FTS5 table (and
separately one with the ``trigram`` tokenizer) instead of trusting the SQLite version number.
:class:`~tamga.search.fts5.Fts5SearchProvider` turns the result into its ``health()``, which is
what ``check-config`` sees.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class Fts5Probe:
    """Result of probing SQLite FTS5 support."""

    fts5: bool
    trigram: bool
    sqlite_version: str
    error: str | None = None


def probe_fts5() -> Fts5Probe:
    """Create and query real in-memory FTS5 tables (default and trigram tokenizer)."""
    version = sqlite3.sqlite_version
    try:
        con = sqlite3.connect(":memory:")
    except sqlite3.Error as exc:
        return Fts5Probe(False, False, version, f"sqlite unavailable: {exc}")
    try:
        try:
            con.execute("CREATE VIRTUAL TABLE probe USING fts5(body)")
            con.execute("INSERT INTO probe(body) VALUES ('alpha beta gamma')")
            rows = con.execute("SELECT rowid FROM probe WHERE probe MATCH 'beta'").fetchall()
            fts5 = len(rows) == 1
        except sqlite3.Error as exc:
            return Fts5Probe(False, False, version, f"fts5 unavailable: {exc}")
        try:
            con.execute("CREATE VIRTUAL TABLE probe_tri USING fts5(body, tokenize='trigram')")
            con.execute("INSERT INTO probe_tri(body) VALUES ('ABCD_EFGH')")
            rows = con.execute("SELECT rowid FROM probe_tri WHERE probe_tri MATCH 'CD_EF'").fetchall()
            trigram = len(rows) == 1
        except sqlite3.Error:
            trigram = False
        return Fts5Probe(fts5, trigram, version)
    finally:
        con.close()

"""Tests of the FTS5 capability probe (real probe and an FTS5-less fake SQLite)."""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from tamga.core.config_loader import probe_fts5

_REAL_CONNECT = sqlite3.connect


def test_real_probe_runs() -> None:
    result = probe_fts5()
    assert result.sqlite_version == sqlite3.sqlite_version
    if result.fts5:
        assert result.error is None


class _NoFts5Connection:
    """A connection whose SQLite build lacks the fts5 module."""

    def execute(self, sql: str, *args: Any) -> Any:
        if "fts5" in sql:
            raise sqlite3.OperationalError("no such module: fts5")
        raise AssertionError(f"unexpected SQL {sql}")

    def close(self) -> None:
        pass


class _NoTrigramConnection:
    """A connection with FTS5 but without the trigram tokenizer."""

    def __init__(self) -> None:
        self._real = _REAL_CONNECT(":memory:")

    def execute(self, sql: str, *args: Any) -> Any:
        if "trigram" in sql:
            raise sqlite3.OperationalError("no such tokenizer: trigram")
        return self._real.execute(sql, *args)

    def close(self) -> None:
        self._real.close()


def test_probe_reports_missing_fts5(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: _NoFts5Connection())
    result = probe_fts5()
    assert result.fts5 is False
    assert result.trigram is False
    assert result.error is not None and "fts5" in result.error


def test_probe_reports_missing_trigram(monkeypatch: pytest.MonkeyPatch) -> None:
    probe_needs_fts5 = probe_fts5()
    if not probe_needs_fts5.fts5:
        pytest.skip("host SQLite has no FTS5")
    monkeypatch.setattr(sqlite3, "connect", lambda *_a, **_k: _NoTrigramConnection())
    result = probe_fts5()
    assert result.fts5 is True
    assert result.trigram is False

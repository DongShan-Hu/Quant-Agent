"""Shared pytest fixtures for the quant_orchestrator test suite.

Run from the repo root:
    py -3.12 -m pytest tests -q
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    """Keep tests away from the real data cache (and each other)."""
    monkeypatch.setenv("QO_CACHE_DIR", str(tmp_path / "qo_cache"))
    yield


@pytest.fixture
def paper_db(tmp_path, monkeypatch):
    """A throwaway paper-trading SQLite file, so tests never touch the real one."""
    from quant_orchestrator.paper import store

    monkeypatch.setattr(store, "DB_PATH", tmp_path / "paper.db")
    store.init_db()
    return store

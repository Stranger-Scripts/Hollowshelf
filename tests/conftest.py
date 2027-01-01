"""Shared fixtures.

Every test gets its own throwaway database, initialised from the real
``collection_schema.sql`` so the fixture also proves the shipped schema
still applies cleanly.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest
from nicegui.storage import Storage

from hollowshelf import config, state
from hollowshelf.config import schema_sql
from hollowshelf.db import Database


@pytest.fixture
def db(tmp_path: Path) -> Iterator[Database]:
    database = Database(tmp_path / "library.db", schema_sql())
    yield database
    database.close()


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Database]:
    """The app's own library, in a folder of its own and past the first-run dialog."""
    monkeypatch.setenv(config.DATA_DIR_ENV, str(tmp_path))
    # The simulation empties NiceGUI's storage folder: never let that be a real one.
    monkeypatch.setattr(Storage, "path", tmp_path / "storage")
    with closing(Database(config.db_path(), schema_sql())) as database:
        database.set_profile("Test", "test@example.com")
        monkeypatch.setattr(state, "db", database)
        yield database

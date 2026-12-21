"""Schema versions and upgrades (DATA-002).

``MIGRATIONS`` is empty until the schema first changes, so these tests install
their own steps to prove the runner: order, backup first, all or nothing.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest

from hollowshelf import backup, config, migrations, state
from hollowshelf.backup import BackupError
from hollowshelf.config import schema_sql
from hollowshelf.db import Database
from hollowshelf.migrations import (
    LibraryTooNewError,
    MigrationError,
    backup_path,
    latest_version,
)

BOOK = {
    "title": "The Dispossessed",
    "authors": ["Ursula K. Le Guin"],
    "genres": ["Science Fiction"],
    "location": "Shelf B3",
    "review": "An ambiguous utopia.",
}


def add_shelfmark(conn: sqlite3.Connection) -> None:
    conn.executescript(
        "ALTER TABLE copy ADD COLUMN shelfmark TEXT;"
        "UPDATE copy SET shelfmark = 'was ' || location;"
    )


def shout_shelfmark(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE copy SET shelfmark = upper(shelfmark)")


def fail_halfway(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM work")
    conn.execute("DROP TABLE work_note")
    raise RuntimeError("boom")


@pytest.fixture
def path(db: Database) -> Path:
    """A closed version 1 library holding one book with a journal note."""
    book_id = db.create_book(BOOK)
    db.add_note(book_id, "quote", "True journey is return.")
    db.close()
    return db.path


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    def _install(*steps: migrations.Migration) -> None:
        monkeypatch.setattr(migrations, "MIGRATIONS", steps)

    return _install


def user_version(path: Path) -> int:
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute("PRAGMA user_version").fetchone()[0]


# -------------------------------------------------------------------- success
def test_upgrade_keeps_the_data_and_runs_in_order(path: Path, install) -> None:
    install(add_shelfmark, shout_shelfmark)

    db = Database(path, schema_sql())
    try:
        (book,) = db.list_books(search="dispossessed")
        full = db.get_book(book["book_id"])
        assert full is not None
        assert {k: full[k] for k in BOOK} == BOOK
        assert [n["content"] for n in db.list_notes(book["book_id"])] == [
            "True journey is return."
        ]
        assert db.list_copies(book["book_id"])[0]["shelfmark"] == "WAS SHELF B3"
        assert db.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        db.close()
    assert user_version(path) == latest_version() == 3


def test_only_pending_steps_run(path: Path, install) -> None:
    install(add_shelfmark)
    Database(path, schema_sql()).close()

    install(add_shelfmark, shout_shelfmark)  # the first would fail if repeated
    Database(path, schema_sql()).close()

    assert user_version(path) == 3


def test_new_library_runs_the_same_steps(path: Path, tmp_path: Path, install) -> None:
    install(add_shelfmark)
    fresh = tmp_path / "fresh.db"
    schemas = []
    for file in (path, fresh):
        db = Database(file, schema_sql())
        rows = db.conn.execute("SELECT name, sql FROM sqlite_master ORDER BY name")
        schemas.append([tuple(r) for r in rows])
        db.close()

    assert schemas[0] == schemas[1]
    assert user_version(fresh) == 2
    assert not backup_path(fresh, 0).exists()  # nothing worth backing up


def test_up_to_date_library_is_not_backed_up_again(path: Path) -> None:
    Database(path, schema_sql()).close()

    assert not list(path.parent.glob("*.bak"))


# ------------------------------------------------------------ backup comes first
def test_backup_holds_the_library_before_the_upgrade(path: Path, install) -> None:
    install(add_shelfmark)
    Database(path, schema_sql()).close()

    assert user_version(backup_path(path, 1)) == 1
    install()
    before = Database(backup_path(path, 1), schema_sql())
    try:
        assert [b["title"] for b in before.list_books()] == ["The Dispossessed"]
    finally:
        before.close()


def test_no_backup_no_upgrade(
    path: Path, install, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args) -> None:
        raise BackupError("damaged")

    install(add_shelfmark)
    monkeypatch.setattr(backup, "write_checked", refuse)
    original = path.read_bytes()

    with pytest.raises(BackupError):
        Database(path, schema_sql())

    assert path.read_bytes() == original


# -------------------------------------------------------------------- failure
def end_transaction(conn: sqlite3.Connection) -> None:
    conn.execute("ROLLBACK")


def orphan_the_copies(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM work")  # foreign keys are off, so no cascade


@pytest.mark.parametrize("bad", [fail_halfway, end_transaction, orphan_the_copies])
def test_failed_upgrade_leaves_the_file_untouched(path: Path, install, bad) -> None:
    install(add_shelfmark, bad)  # the good first step must be undone as well
    original = path.read_bytes()

    with pytest.raises(MigrationError):
        Database(path, schema_sql())

    assert path.read_bytes() == original

    install(add_shelfmark)  # a fixed release then upgrades it normally
    Database(path, schema_sql()).close()
    assert user_version(path) == 2


def test_damage_that_was_already_there_does_not_block(path: Path, install) -> None:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("INSERT INTO copy (work_id, format) VALUES (999, 'ebook')")
        conn.commit()

    install(add_shelfmark)
    Database(path, schema_sql()).close()

    assert user_version(path) == 2


def test_library_from_a_newer_app_is_refused(path: Path, install) -> None:
    install(add_shelfmark)
    Database(path, schema_sql()).close()
    newer = path.read_bytes()

    install()
    with pytest.raises(LibraryTooNewError):
        Database(path, schema_sql())

    assert path.read_bytes() == newer


# --------------------------------------------------------------- app start
def test_app_shows_an_error_instead_of_the_library(
    path: Path, install, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hollowshelf import app

    shown: list[Exception] = []
    monkeypatch.setenv(config.DATA_DIR_ENV, str(path.parent))
    monkeypatch.setattr(state, "db", None)
    monkeypatch.setattr(app, "_register_error_page", shown.append)
    monkeypatch.setattr(app, "_register_pages", lambda: pytest.fail("no library"))
    monkeypatch.setattr(app.ui, "run", lambda **_kwargs: None)
    install(fail_halfway)

    app.main()

    assert [type(e) for e in shown] == [MigrationError]
    assert str(shown[0]) == "boom"

"""Automatic and on-demand backups (DATA-003).

A backup must open as a valid library, old automatic backups rotate out, and
nothing here may ever harm the library or the backups that already exist.
"""

from __future__ import annotations

import multiprocessing
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from hollowshelf import backup, config, state
from hollowshelf.backup import BackupError, backup_on_startup, backup_to, list_backups
from hollowshelf.config import schema_sql
from hollowshelf.db import Database


@pytest.fixture
def library(db: Database) -> Path:
    """The file of an open library holding one book."""
    db.create_book({"title": "The Dispossessed", "authors": ["Le Guin"]})
    return db.path


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "backups"


def titles(path: Path) -> list[str]:
    db = Database(path, schema_sql())
    try:
        return [b["title"] for b in db.list_books(search="dispossessed")]
    finally:
        db.close()


def damage(path: Path) -> None:
    """Overwrite everything after the first page, keeping a valid header."""
    size = path.stat().st_size
    with path.open("r+b") as f:
        f.seek(4096)
        f.write(b"\xff" * (size - 4096))


# ------------------------------------------------------------------ automatic
def test_startup_backup_opens_as_a_valid_library(library: Path, folder: Path) -> None:
    dest = backup_on_startup(library, folder)

    assert dest is not None and dest.parent == folder
    assert list_backups(folder) == [dest]
    assert titles(dest) == ["The Dispossessed"]


def test_first_start_has_nothing_to_back_up(tmp_path: Path, folder: Path) -> None:
    missing = tmp_path / "none.db"

    assert backup_on_startup(missing, folder) is None
    assert not missing.exists()  # connecting would have created it
    assert not folder.exists()


def test_rotation_keeps_only_the_newest(library: Path, folder: Path) -> None:
    made = [backup_on_startup(library, folder, keep=3) for _ in range(5)]

    assert list_backups(folder) == made[:1:-1]


def test_same_clock_reading_never_overwrites_a_backup(
    library: Path, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = datetime(2026, 12, 21, tzinfo=timezone.utc)
    monkeypatch.setattr(backup, "datetime", SimpleNamespace(now=lambda _tz: frozen))

    made = [backup_on_startup(library, folder) for _ in range(3)]

    assert list_backups(folder) == made[::-1]


def test_rotation_leaves_other_files_alone(library: Path, folder: Path) -> None:
    folder.mkdir()
    others = [folder / "library-before-cleanup.db", folder / "notes.txt"]
    for other in others:
        other.write_text("mine")

    for _ in range(3):
        backup_on_startup(library, folder, keep=1)

    assert len(list_backups(folder)) == 1
    assert all(o.read_text() == "mine" for o in others)


def test_damaged_library_never_pushes_out_good_backups(
    db: Database, library: Path, folder: Path
) -> None:
    good = backup_on_startup(library, folder, keep=1)
    assert good is not None
    db.close()
    damage(library)

    with pytest.raises((BackupError, sqlite3.Error)):
        backup_on_startup(library, folder, keep=1)

    assert [p.name for p in folder.iterdir()] == [good.name]
    assert titles(good) == ["The Dispossessed"]


def test_failure_reports_the_real_cause(library: Path, folder: Path) -> None:
    folder.write_text("a file where the backup folder should be")

    with pytest.raises(FileExistsError):
        backup_on_startup(library, folder)


# ------------------------------------------------------------------ on demand
def test_backup_to_a_chosen_path(library: Path, tmp_path: Path) -> None:
    dest = tmp_path / "Mein Bücher Backup.db"

    backup_to(library, dest)

    assert titles(dest) == ["The Dispossessed"]
    assert not list(tmp_path.glob("*.partial"))


def test_existing_file_is_replaced_only_when_confirmed(
    library: Path, tmp_path: Path
) -> None:
    dest = tmp_path / "taken.db"
    dest.write_text("precious")

    with pytest.raises(BackupError, match="exists"):
        backup_to(library, dest)
    assert dest.read_text() == "precious"

    backup_to(library, dest, overwrite=True)
    assert titles(dest) == ["The Dispossessed"]


def test_unusable_destinations_are_refused(library: Path, tmp_path: Path) -> None:
    cases = {
        "not_absolute": Path("backup.db"),
        "is_library": library.parent / "." / library.name,
        "no_folder": tmp_path / "missing" / "backup.db",
        "is_folder": tmp_path,
    }
    for code, dest in cases.items():
        with pytest.raises(BackupError) as caught:
            backup_to(library, dest, overwrite=True)
        assert caught.value.code == code

    assert titles(library) == ["The Dispossessed"]


# -------------------------------------------------------------------- startup
@pytest.fixture
def app_module(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from hollowshelf import app

    monkeypatch.setenv(config.DATA_DIR_ENV, str(tmp_path))
    monkeypatch.setattr(state, "startup_backup_error", None)
    return app


def test_start_backs_up_into_the_data_dir(app_module, library: Path) -> None:
    app_module._startup_backup()

    assert len(list_backups(config.backup_dir())) == 1
    assert state.startup_backup_error is None


def test_window_subprocess_makes_no_second_backup(
    app_module, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    child = SimpleNamespace(name="SpawnProcess-1")
    monkeypatch.setattr(multiprocessing, "current_process", lambda: child)

    app_module._startup_backup()

    assert list_backups(config.backup_dir()) == []


def test_failed_backup_does_not_stop_the_app(
    app_module, library: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(backup, "copy_database", fail)

    app_module._startup_backup()

    assert state.startup_backup_error == "disk full"

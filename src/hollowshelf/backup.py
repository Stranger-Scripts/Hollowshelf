"""Backups of the library (DATA-003).

Complete copies made with SQLite's backup API, of two kinds (``migrations.py``
adds a third, before it upgrades a library):
  * automatic: one per app start in ``<data dir>/backups``, newest ``KEEP`` kept,
  * on demand: written to a path the user picks in Settings.

Every backup is written to a temporary file, checked, and only then moved into
place. Old automatic backups are removed only after a new one succeeded, so a
damaged library or a full disk can never push out the good copies.

No UI imports and no translated text here: problems are raised as
``BackupError`` with a ``code`` that the Settings page turns into a message.
"""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path

KEEP = 10

# UTC, so names sort by age even across daylight-saving changes. Rotation only
# ever touches names matching this pattern, never other files in the folder.
_STAMP = "%Y%m%dT%H%M%S%fZ"
_AUTO_NAME = re.compile(r"library-\d{8}T\d{12}Z\.db")


def copy_database(src: str | Path, dest: str | Path) -> None:
    """Copy a SQLite database with the backup API (safe against open writers).

    ``closing`` matters: a connection's own ``with`` block only ends the
    transaction, and Windows refuses to move or delete a file still open.
    """
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(src)) as source,
        closing(sqlite3.connect(dest)) as target,
    ):
        source.backup(target)


class BackupError(Exception):
    """A backup that was refused or failed its check; ``code`` says why."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def list_backups(folder: Path) -> list[Path]:
    """Automatic backups in ``folder``, newest first."""
    if not folder.is_dir():
        return []
    found = [p for p in folder.iterdir() if _AUTO_NAME.fullmatch(p.name)]
    return sorted(found, key=lambda p: p.name, reverse=True)


def backup_on_startup(library: Path, folder: Path, keep: int = KEEP) -> Path | None:
    """Back up the library and drop all but the newest ``keep`` backups.

    Returns None when there is no library yet (a first start).
    """
    if not library.is_file():
        return None
    now = datetime.now(timezone.utc)
    dest = folder / f"library-{now.strftime(_STAMP)}.db"
    while dest.exists():  # coarse system clocks can return the same time twice
        now += timedelta(microseconds=1)
        dest = folder / f"library-{now.strftime(_STAMP)}.db"
    write_checked(library, dest)
    for old in list_backups(folder)[keep:]:
        old.unlink(missing_ok=True)
    return dest


def backup_to(library: Path, dest: Path, overwrite: bool = False) -> None:
    """Back up the library to a path the user chose."""
    if not dest.is_absolute():
        raise BackupError("not_absolute")
    if dest.resolve() == library.resolve() or (
        dest.exists() and dest.samefile(library)
    ):
        raise BackupError("is_library")
    if not dest.parent.is_dir():
        raise BackupError("no_folder")
    if dest.is_dir():
        raise BackupError("is_folder")
    if dest.exists() and not overwrite:
        raise BackupError("exists")
    write_checked(library, dest)


def write_checked(library: Path, dest: Path) -> None:
    """Copy the library to ``dest``, which only ever holds a complete, valid copy."""
    partial = dest.with_name(dest.name + ".partial")
    try:
        copy_database(library, partial)
        with closing(sqlite3.connect(partial)) as conn:
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise BackupError("damaged")
        os.replace(partial, dest)
    finally:
        with suppress(OSError):  # a failed cleanup must not hide the real error
            partial.unlink()

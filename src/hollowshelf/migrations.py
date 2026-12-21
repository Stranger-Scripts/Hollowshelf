"""Schema versions and upgrades (DATA-002).

``PRAGMA user_version`` holds a database's schema version:
  * 0: a new, empty file, or the flat schema used before D-018,
  * 1: ``collection_schema.sql``, frozen since v0.2.0,
  * 2 and up: one entry in ``MIGRATIONS`` each.

To change the schema, never edit ``collection_schema.sql``: append a function to
``MIGRATIONS``. New databases run the same steps after the frozen schema, so new
and upgraded databases cannot drift apart.

All pending steps run in one transaction. If one fails, everything is rolled back
and ``MigrationError`` is raised with the library as it was.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from . import backup

# Runs inside the upgrade's transaction, with foreign keys off (SQLite needs that
# to rebuild a table) and must not BEGIN, COMMIT or ROLLBACK. The version number
# is set by ``upgrade``.
Migration = Callable[[sqlite3.Connection], None]

FROZEN_VERSION = 1

# The first entry upgrades version 1 to version 2. Append only: never edit,
# reorder or remove an entry once it has been released.
MIGRATIONS: tuple[Migration, ...] = ()


class MigrationError(Exception):
    """An upgrade failed and was rolled back; the library is unchanged."""


class LibraryTooNewError(Exception):
    """The library was written by a newer version of the app."""


def latest_version() -> int:
    return FROZEN_VERSION + len(MIGRATIONS)


def backup_path(library: Path, version: int) -> Path:
    """Where the copy made before upgrading from ``version`` is kept.

    It sits outside the rotating startup backups, so it is never rotated away.
    """
    return library.with_name(f"{library.name}.v{version}.bak")


def upgrade(path: Path, frozen_schema: str) -> None:
    """Bring the database at ``path`` to the latest version, creating it if new."""
    # autocommit=True: otherwise executescript() commits the open transaction.
    with closing(sqlite3.connect(path, autocommit=True)) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > latest_version():
            raise LibraryTooNewError(
                f"schema version {version}, this app knows {latest_version()}"
            )
        if version == latest_version():
            return

        is_flat = version == 0 and _has_table(conn, "book")
        if version > 0 or is_flat:
            # No backup, no upgrade: an error here is passed on as it is.
            backup.write_checked(path, backup_path(path, version))
        try:
            # Has no effect inside a transaction, so it has to come first.
            conn.execute("PRAGMA foreign_keys = OFF")
            conn.execute("BEGIN IMMEDIATE")
            broken_before = _broken_references(conn)
            if version == 0:
                if is_flat:
                    _flat_to_split(conn, frozen_schema)
                else:
                    conn.executescript(frozen_schema)
                version = FROZEN_VERSION
            for step in MIGRATIONS[version - FROZEN_VERSION :]:
                step(conn)
            if not conn.in_transaction:
                raise RuntimeError("a migration ended the transaction")
            # Compared, not required to be zero: damage that was already there
            # must not lock the library out of every future upgrade.
            if _broken_references(conn) > broken_before:
                raise RuntimeError("the upgrade broke references between tables")
            conn.execute(f"PRAGMA user_version = {latest_version()}")
            conn.execute("COMMIT")
        except Exception as error:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise MigrationError(str(error)) from error


def _has_table(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _broken_references(conn: sqlite3.Connection) -> int:
    return len(conn.execute("PRAGMA foreign_key_check").fetchall())


def _flat_to_split(conn: sqlite3.Connection, frozen_schema: str) -> None:
    """Version 0 to 1: the work/copy split (D-018).

    The old tables are renamed out of the way, the frozen schema is applied, the
    data is copied over (one ``work`` plus one ``copy`` per old ``book`` row, with
    the FTS triggers filling the indexes) and the old tables are dropped.
    """
    old_tables = (
        "language", "publisher", "series", "author", "genre",
        "book", "book_author", "book_genre", "book_note",
    )  # fmt: skip
    renames = "\n".join(f"ALTER TABLE {t} RENAME TO old_{t};" for t in old_tables)
    conn.executescript(
        f"""
        DROP TRIGGER book_fts_ai; DROP TRIGGER book_fts_ad; DROP TRIGGER book_fts_au;
        DROP TRIGGER note_fts_ai; DROP TRIGGER note_fts_ad; DROP TRIGGER note_fts_au;
        DROP TABLE book_fts;
        DROP TABLE note_fts;
        {renames}

        {frozen_schema}

        INSERT INTO language  SELECT * FROM old_language;
        INSERT INTO publisher SELECT * FROM old_publisher;
        INSERT INTO series    SELECT * FROM old_series;
        INSERT INTO author    SELECT * FROM old_author;
        INSERT INTO genre     SELECT * FROM old_genre;

        INSERT INTO work (work_id, title, subtitle, isbn13, publication_date,
                          publisher_id, language_id, series_id, series_position,
                          description, cover_image_url, read_status, rating,
                          review, created_at, updated_at)
        SELECT book_id, title, subtitle, isbn13, publication_date,
               publisher_id, language_id, series_id, series_position,
               description, cover_image_url, read_status, rating,
               review, created_at, updated_at
        FROM old_book;

        INSERT INTO copy (work_id, format, page_count, duration_minutes,
                          file_format, location, acquired_date, created_at)
        SELECT book_id, format, page_count, duration_minutes,
               file_format, location, acquired_date, created_at
        FROM old_book;

        INSERT INTO work_author (work_id, author_id, role, author_order)
        SELECT book_id, author_id, role, author_order FROM old_book_author;

        INSERT INTO work_genre (work_id, genre_id)
        SELECT book_id, genre_id FROM old_book_genre;

        INSERT INTO work_note (note_id, work_id, note_date, entry_type, content)
        SELECT note_id, book_id, note_date, entry_type, content FROM old_book_note;

        DROP TABLE old_book_note;
        DROP TABLE old_book_genre;
        DROP TABLE old_book_author;
        DROP TABLE old_book;
        DROP TABLE old_genre;
        DROP TABLE old_author;
        DROP TABLE old_series;
        DROP TABLE old_publisher;
        DROP TABLE old_language;
        """
    )

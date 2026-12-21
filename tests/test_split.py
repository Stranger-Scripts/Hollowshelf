"""The work/copy split (D-018) and the flat→split conversion.

The flat public API ("book" = work + primary copy) must put fields in the
right tables, keep copy-less works (future wishlist entries) out of the
library list, and convert a pre-split database in place without losing data
— `tests/fixtures/legacy_schema_v1.sql` is a frozen copy of the old schema.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from hollowshelf.config import schema_sql
from hollowshelf.db import Database

FIXTURES = Path(__file__).parent / "fixtures"

BOOK = {
    "title": "The Left Hand of Darkness",
    "isbn13": "9780441478125",
    "format": "audiobook",
    "duration_minutes": 580,
    "location": "Audible",
    "acquired_date": "2026-01-15",
    "read_status": "read",
    "rating": 5,
    "review": "Gethen stays with you.",
    "authors": ["Ursula K. Le Guin"],
    "genres": ["Science Fiction"],
}


# ------------------------------------------------------------- field split
def test_create_book_splits_into_work_and_copy(db: Database) -> None:
    book_id = db.create_book(BOOK)

    work = db.conn.execute(
        "SELECT * FROM work WHERE work_id = ?", (book_id,)
    ).fetchone()
    copies = db.list_copies(book_id)

    assert work["title"] == "The Left Hand of Darkness"
    assert work["review"] == "Gethen stays with you."
    assert work["rating"] == 5
    assert len(copies) == 1
    assert copies[0]["format"] == "audiobook"
    assert copies[0]["duration_minutes"] == 580
    assert copies[0]["location"] == "Audible"
    assert copies[0]["acquired_date"] == "2026-01-15"


def test_update_edits_the_primary_copy_in_place(db: Database) -> None:
    book_id = db.create_book(BOOK)

    db.update_book(book_id, {**BOOK, "format": "physical", "location": "Shelf B3"})

    copies = db.list_copies(book_id)
    assert len(copies) == 1  # updated, not duplicated
    assert copies[0]["format"] == "physical"
    assert copies[0]["location"] == "Shelf B3"


def test_update_only_touches_the_primary_copy(db: Database) -> None:
    book_id = db.create_book(BOOK)
    db.conn.execute(
        "INSERT INTO copy (work_id, format, location) VALUES (?, 'ebook', 'Kindle')",
        (book_id,),
    )
    db.conn.commit()

    db.update_book(book_id, {**BOOK, "location": "Shelf A1"})

    copies = db.list_copies(book_id)
    assert [c["location"] for c in copies] == ["Shelf A1", "Kindle"]


def test_copyless_work_stays_out_of_the_library_list(db: Database) -> None:
    db.create_book(BOOK)
    db.conn.execute("INSERT INTO work (title) VALUES ('Wishlist only')")
    db.conn.commit()

    assert [b["title"] for b in db.list_books()] == ["The Left Hand of Darkness"]


def test_format_filter_matches_any_copy(db: Database) -> None:
    book_id = db.create_book(BOOK)  # primary copy: audiobook
    db.conn.execute(
        "INSERT INTO copy (work_id, format) VALUES (?, 'ebook')", (book_id,)
    )
    db.conn.commit()

    assert [b["book_id"] for b in db.list_books(fmt="ebook")] == [book_id]
    assert db.list_books(fmt="physical") == []


# ------------------------------------------------------- flat → split in place
@pytest.fixture
def legacy_db_path(tmp_path: Path) -> Path:
    """A populated database in the pre-D-018 flat schema."""
    path = tmp_path / "library.db"
    conn = sqlite3.connect(path)
    conn.executescript((FIXTURES / "legacy_schema_v1.sql").read_text("utf-8"))
    conn.executescript(
        """
        INSERT INTO author (first_name, last_name, sort_name)
        VALUES ('Ursula K.', 'Le Guin', 'Le Guin, Ursula K.');
        INSERT INTO genre (name) VALUES ('Science Fiction');
        INSERT INTO series (name) VALUES ('Hainish Cycle');
        INSERT INTO book (book_id, title, isbn13, format, series_id,
                          series_position, location, acquired_date,
                          read_status, rating, review)
        VALUES (7, 'The Left Hand of Darkness', '9780441478125', 'physical',
                1, 4.0, 'Shelf B3', '2026-01-15', 'read', 5, 'Gethen stays with you.');
        INSERT INTO book_author (book_id, author_id) VALUES (7, 1);
        INSERT INTO book_genre (book_id, genre_id) VALUES (7, 1);
        INSERT INTO book_note (book_id, entry_type, content)
        VALUES (7, 'quote', 'Light is the left hand of darkness.');
        """
    )
    conn.commit()
    conn.close()
    return path


def test_conversion_preserves_the_data(legacy_db_path: Path) -> None:
    db = Database(legacy_db_path, schema_sql())
    try:
        book = db.get_book(7)  # ids survive the conversion
        assert book is not None
        assert book["title"] == "The Left Hand of Darkness"
        assert book["authors"] == ["Ursula K. Le Guin"]
        assert book["genres"] == ["Science Fiction"]
        assert book["series"] == "Hainish Cycle"
        assert book["format"] == "physical"
        assert book["location"] == "Shelf B3"
        assert book["acquired_date"] == "2026-01-15"
        assert book["review"] == "Gethen stays with you."
        assert [n["content"] for n in db.list_notes(7)] == [
            "Light is the left hand of darkness."
        ]
        # The rebuilt FTS indexes work, through both catalog and notes.
        assert [b["book_id"] for b in db.list_books(search="darkness")] == [7]
        assert [b["book_id"] for b in db.list_books(search="light")] == [7]
    finally:
        db.close()


def test_conversion_writes_a_backup_and_drops_the_old_tables(
    legacy_db_path: Path,
) -> None:
    db = Database(legacy_db_path, schema_sql())
    try:
        tables = {
            r["name"]
            for r in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "book" not in tables and "work" in tables and "copy" in tables
        assert not any(t.startswith("old_") for t in tables)
        assert db.conn.execute("PRAGMA user_version").fetchone()[0] == 1
    finally:
        db.close()

    # The backup still holds the untouched flat database (the backup API
    # copies pages, so byte-identity with the source isn't guaranteed).
    backup = legacy_db_path.with_name(legacy_db_path.name + ".pre-split.bak")
    with closing(sqlite3.connect(backup)) as snap:
        assert snap.execute("SELECT title FROM book WHERE book_id = 7").fetchone() == (
            "The Left Hand of Darkness",
        )


def test_converted_schema_matches_a_fresh_one(
    legacy_db_path: Path, tmp_path: Path
) -> None:
    """Converted and freshly created databases must never drift apart."""

    def schema_of(db: Database) -> dict[str, set[str]]:
        tables = [
            r["name"]
            for r in db.conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%'"
            )
        ]
        return {
            t: {r["name"] for r in db.conn.execute(f"PRAGMA table_info({t})")}
            for t in tables
        }

    converted = Database(legacy_db_path, schema_sql())
    fresh = Database(tmp_path / "fresh.db", schema_sql())
    try:
        assert schema_of(converted) == schema_of(fresh)
    finally:
        converted.close()
        fresh.close()


def test_already_converted_database_is_left_alone(legacy_db_path: Path) -> None:
    Database(legacy_db_path, schema_sql()).close()
    backup = legacy_db_path.with_name(legacy_db_path.name + ".pre-split.bak")
    first_backup = backup.read_bytes()

    db = Database(legacy_db_path, schema_sql())  # reopen: no second conversion
    try:
        assert db.get_book(7) is not None
    finally:
        db.close()
    assert backup.read_bytes() == first_backup

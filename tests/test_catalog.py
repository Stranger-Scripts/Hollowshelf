"""Catalog rules in the database layer (CAT-001 to CAT-005, CAT-007).

What the form does with them is covered in ``test_catalog_ui.py``.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from hollowshelf.config import schema_sql
from hollowshelf.db import Database


def _count(db: Database, table: str) -> int:
    return db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def _saved(db: Database, **fields) -> dict:
    """Create an item and read it back."""
    book = db.get_book(db.create_book({"title": "Dune", **fields}))
    assert book is not None
    return book


# ------------------------------------------------------ CAT-001: add an item
def test_a_title_is_enough(db: Database) -> None:
    book_id = db.create_book({"title": "Dune"})

    assert [b["book_id"] for b in db.list_books()] == [book_id]
    assert [b["book_id"] for b in db.list_books(search="dune")] == [book_id]


# ---------------------------------------------- CAT-002: edit and delete one
def test_edits_survive_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "library.db"
    with closing(Database(path, schema_sql())) as db:
        book_id = db.create_book({"title": "Dnue", "location": "Shelf A1"})
        db.update_book(book_id, {"title": "Dune", "location": "Shelf B3"})

    with closing(Database(path, schema_sql())) as db:
        book = db.get_book(book_id)
    assert book is not None
    assert (book["title"], book["location"]) == ("Dune", "Shelf B3")


def test_search_follows_edits_and_deletes(db: Database) -> None:
    book_id = db.create_book({"title": "Dune"})
    db.add_note(book_id, "note", "The gom jabbar scene.")

    db.update_book(book_id, {"title": "Hyperion"})
    assert db.list_books(search="dune") == []
    assert [b["book_id"] for b in db.list_books(search="hyperion")] == [book_id]

    db.delete_book(book_id)
    for word in ("hyperion", "jabbar"):
        assert db.list_books(search=word) == []
    # Ask the indexes themselves too: the search above joins them to the items.
    for index in ("work_fts", "note_fts"):
        hits = db.conn.execute(
            f"SELECT rowid FROM {index} WHERE {index} MATCH 'hyperion OR jabbar'"
        ).fetchall()
        assert hits == []


# ---------------------------------------------------------- CAT-003: formats
@pytest.mark.parametrize(
    "fields",
    [
        {"format": "physical", "page_count": 617},
        {"format": "ebook", "page_count": 617, "file_format": "EPUB"},
        {"format": "audiobook", "duration_minutes": 1262, "file_format": "M4B"},
    ],
    ids=lambda fields: fields["format"],
)
def test_each_format_keeps_its_own_fields(db: Database, fields: dict) -> None:
    book = _saved(db, **fields)
    assert {key: book[key] for key in fields} == fields


@pytest.mark.parametrize(
    "bad",
    [{"format": "vinyl"}, {"read_status": "lost"}, {"rating": 0}, {"rating": 6}],
    ids=str,
)
def test_a_rejected_item_leaves_nothing_behind(db: Database, bad: dict) -> None:
    """CAT-003 and CAT-007: the database itself refuses unknown values."""
    with pytest.raises(sqlite3.IntegrityError):
        db.create_book({"title": "Dune", "publisher": "Ace", "authors": ["A"], **bad})

    db.set_setting("any", "later write")  # must not save the leftovers with it
    for table in ("work", "copy", "author", "publisher"):
        assert _count(db, table) == 0, f"{table} kept rows of a rejected item"


def test_a_rejected_edit_leaves_the_item_as_it_was(db: Database) -> None:
    book_id = db.create_book({"title": "Dune", "authors": ["Frank Herbert"]})
    before = db.get_book(book_id)

    with pytest.raises(sqlite3.IntegrityError):
        db.update_book(book_id, {"title": "Changed", "format": "vinyl"})

    db.set_setting("any", "later write")
    assert db.get_book(book_id) == before


# ----------------------------------------------------- CAT-004: contributors
def test_contributors_keep_their_order(db: Database) -> None:
    db.create_book({"title": "Mort", "authors": ["Terry Pratchett"]})  # known first

    book = _saved(
        db,
        title="Good Omens",
        authors=["Neil Gaiman", "Terry Pratchett"],
        narrators=["Michael Sheen", "David Tennant", "Rebecca Front"],
    )
    assert book["authors"] == ["Neil Gaiman", "Terry Pratchett"]
    assert book["narrators"] == ["Michael Sheen", "David Tennant", "Rebecca Front"]
    [listed] = db.list_books(search="omens")
    assert listed["authors"] == "Neil Gaiman, Terry Pratchett"


def test_contributors_can_be_reordered(db: Database) -> None:
    book_id = db.create_book({"title": "Good Omens", "authors": ["A One", "B Two"]})
    db.update_book(book_id, {"title": "Good Omens", "authors": ["B Two", "A One"]})

    [listed] = db.list_books()
    assert listed["authors"] == "B Two, A One"


def test_a_person_is_stored_once_across_items_and_roles(db: Database) -> None:
    _saved(db, title="Coraline", authors=["Neil Gaiman"], narrators=["Neil Gaiman"])
    _saved(db, title="Stardust", authors=["Neil  Gaiman "])  # stray spaces
    assert _count(db, "author") == 1


# ----------------------------------------------------------- CAT-005: series
def test_series_positions_can_be_fractions(db: Database) -> None:
    book = _saved(db, series="The Expanse", series_position=1.5)
    assert (book["series"], book["series_position"]) == ("The Expanse", 1.5)


def test_a_series_is_stored_once_and_can_be_removed(db: Database) -> None:
    db.create_book({"title": "Dune", "series": "Dune", "series_position": 1})
    second = db.create_book({"title": "Dune Messiah", "series": "Dune"})
    assert _count(db, "series") == 1

    db.update_book(second, {"title": "Dune Messiah", "series": ""})
    book = db.get_book(second)
    assert book is not None and book["series"] is None


# ------------------------------------------------ CAT-007: personal metadata
@pytest.mark.parametrize("status", ["unread", "reading", "read", "dnf", "reference"])
def test_every_reading_status_is_accepted(db: Database, status: str) -> None:
    assert _saved(db, read_status=status)["read_status"] == status


@pytest.mark.parametrize("rating", [None, 1, 2, 3, 4, 5])
def test_every_rating_is_accepted(db: Database, rating: int | None) -> None:
    assert _saved(db, rating=rating)["rating"] == rating


def test_the_acquisition_date_is_kept(db: Database) -> None:
    assert _saved(db, acquired_date="2026-01-15")["acquired_date"] == "2026-01-15"

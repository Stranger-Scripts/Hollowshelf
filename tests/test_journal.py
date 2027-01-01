"""The review, the reading journal and referential integrity (REV-001, REV-002, DATA-005)."""

from __future__ import annotations

import sqlite3
from datetime import timedelta, timezone

import pytest
from nicegui import ui
from nicegui.testing import User
from simulation import newest, on, simulate

from hollowshelf.db import Database
from hollowshelf.ui import common
from hollowshelf.ui.book_form import _entry_date


def _contents(db: Database, book_id: int) -> list[str]:
    return [n["content"] for n in db.list_notes(book_id)]


# ------------------------------------------------------- REV-001: the review
def test_the_review_has_a_live_preview_and_is_saved(library: Database) -> None:
    book_id = library.create_book({"title": "Dune", "review": "Old."})

    async def scenario(user: User) -> None:
        await user.open(f"/book/{book_id}")
        # Editors and previews in page order: description, review, (journal).
        editors = sorted(user.find(ui.codemirror).elements, key=lambda e: e.id)
        previews = sorted(user.find(ui.markdown).elements, key=lambda e: e.id)
        assert (editors[1].value, previews[1].content) == ("Old.", "Old.")

        editors[1].value = "**Spice** must flow."
        assert previews[1].content == "**Spice** must flow."
        user.find("Save").click()
        await user.should_see("Saved")

    simulate(scenario)
    book = library.get_book(book_id)
    assert book is not None and book["review"] == "**Spice** must flow."


# ------------------------------------------------------ REV-002: the journal
@pytest.mark.parametrize("kind", ["note", "review", "quote", "progress"])
def test_every_entry_type_is_accepted(db: Database, kind: str) -> None:
    book_id = db.create_book({"title": "Dune"})
    db.add_note(book_id, kind, "Text")
    [entry] = db.list_notes(book_id)
    assert (entry["entry_type"], entry["content"]) == (kind, "Text")
    assert kind in common.entry_types()


def test_entries_build_up_newest_first(db: Database) -> None:
    dune, other = db.create_book({"title": "Dune"}), db.create_book({"title": "Other"})
    for text in ("first", "second", "third"):
        db.add_note(dune, "progress", text)
    db.add_note(other, "note", "elsewhere")
    assert _contents(db, dune) == ["third", "second", "first"]

    # The date decides, not the order they were written in.
    db.conn.execute(
        "UPDATE work_note SET note_date = '2020-01-01 10:00:00' WHERE content = 'third'"
    )
    db.conn.commit()
    assert _contents(db, dune) == ["second", "first", "third"]


def test_editing_the_item_keeps_its_journal(db: Database) -> None:
    book_id = db.create_book({"title": "Dune", "review": "Good."})
    db.add_note(book_id, "review", "Second read: better.")
    db.update_book(book_id, {"title": "Dune", "review": "Great."})
    assert _contents(db, book_id) == ["Second read: better."]


def test_writing_and_deleting_entries_on_the_page(library: Database) -> None:
    book_id = library.create_book({"title": "Dune"})

    async def scenario(user: User) -> None:
        await user.open(f"/book/{book_id}")
        await user.should_see("No notes yet.")
        editor = newest(user.find(ui.codemirror).elements)

        editor.value = "   "
        user.find("Add note").click()
        await user.should_see("Write something first")
        assert library.list_notes(book_id) == []

        [kind] = user.find(kind=ui.select, content="Type").elements
        kind.value = "quote"
        editor.value = "Fear is the mind-killer."
        user.find("Add note").click()
        await user.should_see("Fear is the mind-killer.")
        await user.should_see("Quote · ")
        assert editor.value == ""  # ready for the next one
        assert library.list_notes(book_id)[0]["entry_type"] == "quote"

        bins = [
            b
            for b in user.find(ui.button).elements
            if b.props.get("icon") == "delete" and not b.text
        ]
        assert len(bins) == 1
        on(user, bins[0]).click()
        await user.should_see("No notes yet.")

    simulate(scenario)
    assert library.list_notes(book_id) == []


def test_entry_dates_are_shown_in_local_time() -> None:
    berlin = timezone(timedelta(hours=1))
    # Stored in UTC; half past midnight in Berlin is already the next day.
    assert _entry_date("2026-12-31 23:30:00", berlin) == "2027-01-01 00:30"
    assert _entry_date("some day") == "some day"


# ------------------------------------------- DATA-005: referential integrity
def _check_indexes(db: Database) -> None:
    """Raises if a full-text index doesn't match the table it was built from."""
    for index in ("work_fts", "note_fts"):
        db.conn.execute(
            f"INSERT INTO {index}({index}, rank) VALUES('integrity-check', 1)"
        )


def test_foreign_keys_are_enforced(db: Database) -> None:
    assert db.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError):
        db.add_note(404, "note", "For a book that doesn't exist")


def test_indexes_stay_in_sync(db: Database) -> None:
    book_id = db.create_book({"title": "Dune", "review": "Good."})
    db.create_book({"title": "Other"})
    db.add_note(book_id, "note", "First")
    db.add_note(book_id, "note", "Second")
    _check_indexes(db)

    db.update_book(book_id, {"title": "Dune Messiah", "subtitle": "New"})
    db.conn.execute("UPDATE work_note SET content = 'Edited' WHERE content = 'First'")
    _check_indexes(db)

    db.delete_note(db.list_notes(book_id)[0]["note_id"])
    _check_indexes(db)

    db.delete_book(book_id)
    _check_indexes(db)
    assert db.conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_the_index_check_notices_a_mismatch(db: Database) -> None:
    db.create_book({"title": "Dune"})
    db.conn.execute("DROP TRIGGER work_fts_au")
    db.conn.execute("UPDATE work SET title = 'Changed'")
    with pytest.raises(sqlite3.DatabaseError):
        _check_indexes(db)


def test_a_rejected_note_leaves_no_open_transaction(db: Database) -> None:
    """An open one would lock the library file until the next write."""
    book_id = db.create_book({"title": "Dune"})
    with pytest.raises(sqlite3.IntegrityError):
        db.add_note(book_id, "banana", "Text")
    assert not db.conn.in_transaction

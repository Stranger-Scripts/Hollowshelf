"""Adding, editing and deleting an item through the real pages (CAT-001 to CAT-007).

Runs the pages in NiceGUI's user simulation: no browser, no network.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable, Iterator
from contextlib import closing
from pathlib import Path

import pytest
from nicegui import ui
from nicegui.storage import Storage
from nicegui.testing import User, UserInteraction, user_simulation

from hollowshelf import config, state
from hollowshelf.app import _register_pages
from hollowshelf.config import schema_sql
from hollowshelf.db import Database
from hollowshelf.ui import common

Scenario = Callable[[User], Awaitable[None]]


@pytest.fixture
def library(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Database]:
    """The app's library, in a folder of its own and past the first-run dialog."""
    monkeypatch.setenv(config.DATA_DIR_ENV, str(tmp_path))
    # The simulation empties NiceGUI's storage folder: never let that be a real one.
    monkeypatch.setattr(Storage, "path", tmp_path / "storage")
    with closing(Database(config.db_path(), schema_sql())) as db:
        db.set_profile("Test", "test@example.com")
        monkeypatch.setattr(state, "db", db)
        yield db


def simulate(scenario: Scenario) -> None:
    async def main() -> None:
        async with user_simulation() as user:
            _register_pages()
            await scenario(user)

    # On its way out the simulation drops the modules that define pages.
    modules = dict(sys.modules)
    try:
        asyncio.run(main())
    finally:
        sys.modules.update(modules)


def _grid_titles(user: User) -> list[str]:
    [grid] = user.find(ui.aggrid).elements
    return [row["title"] for row in grid.options["rowData"]]


def _newest[E: ui.element](elements: set[E]) -> E:
    """The one created last: in a dialog, or in the form below the lookup."""
    return max(elements, key=lambda element: element.id)


def _field(user: User, label: str) -> ui.input:
    return _newest(user.find(kind=ui.input, content=label).elements)


def test_adding_an_item_with_only_a_title(library: Database) -> None:
    async def scenario(user: User) -> None:
        await user.open("/book/new")
        _field(user, "Title").value = "Dune"
        user.find("Save").click()
        await user.should_see("Book added")

        await user.open("/")
        assert _grid_titles(user) == ["Dune"]

    simulate(scenario)
    assert [b["title"] for b in library.list_books(search="dune")] == ["Dune"]


@pytest.mark.parametrize("title", ["", "   "])
def test_saving_without_a_title_is_refused(library: Database, title: str) -> None:
    async def scenario(user: User) -> None:
        await user.open("/book/new")
        _field(user, "Title").value = title
        _field(user, "Publisher").value = "Ace Books"
        user.find("Save").click()
        await user.should_see("Title is required")
        assert _field(user, "Publisher").value == "Ace Books"  # nothing is lost

    simulate(scenario)
    assert library.list_books() == []


def test_removing_the_title_of_an_item_is_refused(library: Database) -> None:
    book_id = library.create_book({"title": "Dune"})

    async def scenario(user: User) -> None:
        await user.open(f"/book/{book_id}")
        _field(user, "Title").value = ""
        user.find("Save").click()
        await user.should_see("Title is required")

    simulate(scenario)
    assert [b["title"] for b in library.list_books()] == ["Dune"]


def test_the_form_shows_what_was_saved_and_keeps_it(library: Database) -> None:
    """Saving an unchanged form changes nothing: every field makes the round trip."""
    book_id = library.create_book(
        {
            "title": "Good Omens",
            "subtitle": "The Nice and Accurate Prophecies",
            "authors": ["Neil Gaiman", "Terry Pratchett"],
            "narrators": ["Michael Sheen", "David Tennant"],
            "genres": ["Fantasy", "Humour"],
            "format": "audiobook",
            "duration_minutes": 720,
            "file_format": "M4B",
            "page_count": 432,
            "read_status": "dnf",
            "rating": 4,
            "acquired_date": "2026-01-15",
            "series": "Good Omens",
            "series_position": 1.5,
            "language": "en",
            "isbn13": "9780060853983",
            "publisher": "HarperTorch",
            "publication_date": "2006",
            "location": "Audible",
            "description": "An angel and a demon.",
            "review": "Very funny.",
        }
    )
    before = library.get_book(book_id)
    assert before is not None

    async def scenario(user: User) -> None:
        await user.open(f"/book/{book_id}")
        assert _field(user, "Location").value == "Audible"  # CAT-006
        user.find("Save").click()
        await user.should_see("Saved")

    simulate(scenario)
    after = library.get_book(book_id)
    assert after is not None
    assert {**after, "updated_at": ""} == {**before, "updated_at": ""}


def test_changing_the_location(library: Database) -> None:
    book_id = library.create_book({"title": "Dune", "location": "Shelf A1"})

    async def scenario(user: User) -> None:
        await user.open(f"/book/{book_id}")
        _field(user, "Location").value = "Kindle"
        user.find("Save").click()
        await user.should_see("Saved")
        await user.open(f"/book/{book_id}")
        assert _field(user, "Location").value == "Kindle"

    simulate(scenario)


def test_deleting_asks_first(library: Database) -> None:
    book_id = library.create_book({"title": "Dune"})
    question = "Delete this book and all its notes?"

    async def scenario(user: User) -> None:
        await user.open(f"/book/{book_id}")
        await user.should_not_see(question)
        user.find("Delete").click()
        await user.should_see(question)
        assert library.get_book(book_id) is not None  # not before the answer

        confirm = _newest(user.find(kind=ui.button, content="Delete").elements)
        UserInteraction(user, {confirm}, None).click()
        await user.should_see("Deleted")

    simulate(scenario)
    assert library.list_books() == []


def test_the_form_offers_exactly_what_the_database_accepts(library: Database) -> None:
    """The option lists are written by hand, next to the schema's CHECKs."""
    for fmt in common.formats():
        library.create_book({"title": fmt, "format": fmt})
    for status in common.read_statuses():
        library.create_book({"title": status, "read_status": status})
    for rating in common.RATINGS:
        library.create_book({"title": str(rating), "rating": rating or None})
    assert set(common.formats()) == {"physical", "ebook", "audiobook"}
    assert set(common.read_statuses()) == {
        "unread",
        "reading",
        "read",
        "dnf",
        "reference",
    }
    assert set(common.RATINGS) == {0, 1, 2, 3, 4, 5}

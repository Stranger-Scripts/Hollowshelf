"""Search, filters and the library grid (SRCH-001 to SRCH-003)."""

from __future__ import annotations

import pytest
from nicegui import ui
from nicegui.testing import User
from simulation import field, grid, grid_titles, on, simulate

from hollowshelf.db import Database


def _titles(db: Database, search: str, **filters: str) -> list[str]:
    return [b["title"] for b in db.list_books(search, **filters)]


@pytest.fixture
def shelf(db: Database) -> Database:
    db.create_book(
        {
            "title": "The Hobbit",
            "subtitle": "There and Back Again",
            "authors": ["J. R. R. Tolkien"],
            "description": "A burglar for hire.",
            "review": "Cosy and grand.",
            "format": "physical",
            "read_status": "read",
        }
    )
    db.create_book(
        {
            "title": "Der Wüstenplanet",
            "authors": ["Frank Herbert"],
            "format": "audiobook",
            "read_status": "unread",
        }
    )
    db.create_book(
        {
            "title": "Ficciones",
            "authors": ["Jorge Luis Bórges"],
            "format": "ebook",
            "read_status": "unread",
        }
    )
    return db


# -------------------------------------------------- SRCH-002: full-text search
@pytest.mark.parametrize("query", ["hobbit", "back again", "burglar", "cosy", "HOB"])
def test_every_catalog_text_is_searched(shelf: Database, query: str) -> None:
    assert _titles(shelf, query) == ["The Hobbit"]


@pytest.mark.parametrize(
    ("query", "title"),
    [
        ("tolk", "The Hobbit"),
        ("frank herbert", "Der Wüstenplanet"),
        ("Borges", "Ficciones"),
        ("bórges", "Ficciones"),
        ("wusten", "Der Wüstenplanet"),
        ("tolkien hobbit", "The Hobbit"),  # one word from each
    ],
)
def test_authors_prefixes_and_diacritics(shelf: Database, query, title) -> None:
    assert _titles(shelf, query) == [title]


@pytest.mark.parametrize("query", ["olkien", "tolkien wüstenplanet", "frank tolkien"])
def test_every_word_has_to_match_from_its_start(shelf: Database, query: str) -> None:
    assert _titles(shelf, query) == []


def test_search_follows_a_changed_author(shelf: Database) -> None:
    [book] = shelf.list_books("tolkien")
    shelf.update_book(book["book_id"], {"title": "The Hobbit", "authors": ["Someone"]})
    assert _titles(shelf, "tolkien") == []
    assert _titles(shelf, "someone") == ["The Hobbit"]


def test_better_hits_come_first(db: Database) -> None:
    def add(title: str, note: str = "", **fields) -> None:
        book_id = db.create_book({"title": title, **fields})
        if note:
            db.add_note(book_id, "note", note)

    # In alphabetical order this would be the wrong way round.
    add("Alpha", note="Reminds me of dragons.")
    add("Beta", description="Somewhere in it there are dragons.")
    add("Dragons")
    assert _titles(db, "dragons") == ["Dragons", "Beta", "Alpha"]
    assert _titles(db, "") == ["Alpha", "Beta", "Dragons"]


def test_an_authors_own_books_come_before_mentions(db: Database) -> None:
    db.create_book({"title": "A Saga", "description": "In the spirit of Tolkien."})
    for title in ("The Hobbit", "Roverandom"):
        db.create_book({"title": title, "authors": ["J. R. R. Tolkien"]})
    assert _titles(db, "tolkien") == ["Roverandom", "The Hobbit", "A Saga"]


@pytest.mark.parametrize(
    "query", ['"', '"hob', "hob*", "title:", "NEAR(", "(", "AND", "-", "%", "_", "\\"]
)
def test_malformed_input_never_raises(shelf: Database, query: str) -> None:
    found = _titles(shelf, query)
    # "and" is a word like any other: "There and Back Again".
    assert found == (["The Hobbit"] if "hob" in query or query == "AND" else [])


def test_punctuation_falls_back_to_a_plain_search(db: Database) -> None:
    db.create_book({"title": "???"})
    db.create_book({"title": "100 %"})
    db.create_book({"title": "Dune"})
    assert _titles(db, "??") == ["???"]
    assert _titles(db, "%") == ["100 %"]  # not "anything"


def test_an_unusable_index_query_falls_back_too(shelf: Database, monkeypatch) -> None:
    monkeypatch.setattr(Database, "_fts_match", staticmethod(lambda query: '"'))
    assert _titles(shelf, "obbi") == ["The Hobbit"]


# ---------------------------------------------------------- SRCH-003: filters
def test_filters_combine_with_each_other_and_the_search(shelf: Database) -> None:
    assert _titles(shelf, "", status="unread") == ["Der Wüstenplanet", "Ficciones"]
    assert _titles(shelf, "", fmt="ebook") == ["Ficciones"]
    assert _titles(shelf, "", status="unread", fmt="audiobook") == ["Der Wüstenplanet"]
    assert _titles(shelf, "", status="read", fmt="ebook") == []
    assert _titles(shelf, "herbert", status="unread") == ["Der Wüstenplanet"]
    assert _titles(shelf, "herbert", status="read") == []


def test_searching_and_filtering_on_the_page(library: Database) -> None:
    library.create_book({"title": "Dune", "read_status": "read"})
    library.create_book({"title": "Dune Messiah", "format": "ebook"})
    library.create_book({"title": "Hyperion", "format": "ebook"})

    async def scenario(user: User) -> None:
        def choose(label: str, value: str | None) -> None:
            [select] = user.find(kind=ui.select, content=label).elements
            select.value = value
            on(user, select).trigger("update:model-value")

        def search(text: str) -> None:
            field(user, "Search").value = text
            on(user, field(user, "Search")).trigger("update:model-value")

        await user.open("/")
        await user.should_see("3 books")
        search("dune")
        assert grid_titles(user) == ["Dune", "Dune Messiah"]
        choose("Format", "ebook")
        assert grid_titles(user) == ["Dune Messiah"]
        await user.should_see("1 book")
        choose("Format", None)
        choose("Status", "read")
        assert grid_titles(user) == ["Dune"]
        choose("Status", None)
        search("")
        assert grid_titles(user) == ["Dune", "Dune Messiah", "Hyperion"]

    simulate(scenario)


# --------------------------------------------------------- SRCH-001: the grid
def test_the_grid_shows_the_columns_and_opens_an_item(library: Database) -> None:
    book_id = library.create_book(
        {
            "title": "Good Omens",
            "authors": ["Neil Gaiman", "Terry Pratchett"],
            "series": "Omens",
            "format": "audiobook",
            "read_status": "dnf",
            "rating": 4,
            "publication_date": "2006-05-01",
        }
    )
    library.create_book({"title": "Bare"})

    async def scenario(user: User) -> None:
        await user.open("/")
        columns = [c["headerName"] for c in grid(user).options["columnDefs"]]
        assert columns == [
            "Title",
            "Author(s)",
            "Series",
            "Format",
            "Status",
            "Rating",
            "Year",
        ]
        fields = [c["field"] for c in grid(user).options["columnDefs"]]
        bare, full = grid(user).options["rowData"]
        assert [full[f] for f in fields] == [
            "Good Omens",
            "Neil Gaiman, Terry Pratchett",
            "Omens",
            "Audiobook",
            "Did not finish",
            "★★★★",
            "2006",
        ]
        assert [bare[f] for f in fields] == [
            "Bare", "", "", "Physical", "Unread", "", ""
        ]  # fmt: skip

        on(user, grid(user)).trigger("rowDoubleClicked", {"data": full})
        await user.should_see("Edit · Good Omens")
        assert user.back_history[-1] == f"/book/{book_id}"

    simulate(scenario)

"""Input validation in the book form (CAT-009)."""

from __future__ import annotations

import pytest
from nicegui.testing import User
from simulation import field, lookup_field, on, simulate

from hollowshelf import config, state
from hollowshelf.book_client import BookClient, BookResult, MetadataProvider
from hollowshelf.db import Database
from hollowshelf.validation import is_date, is_isbn

GOOD_ISBN, BAD_ISBN = "9780441013593", "9780441013594"
ISBN_HINT = "Not a valid ISBN"
DATE_HINT = "Not a valid date"


# ------------------------------------------------------------------ the rules
@pytest.mark.parametrize(
    "text",
    [
        "9780441013593",
        "978-0-441-01359-3",
        " 978 0 441 01359 3 ",
        "9791032305690",  # the newer 979 prefix
        "0441013597",  # the lookup fills in an ISBN-10 if there is no ISBN-13
        "080442957X",
        "0-8044-2957-x",
    ],
)
def test_valid_isbns(text: str) -> None:
    assert is_isbn(text)


@pytest.mark.parametrize(
    "text",
    [
        "9780441013594",  # wrong check digit
        "9780441031593",  # two digits swapped
        "978044101359",  # a digit missing
        "97804410135933",
        "4006381333931",  # a correct barcode, but not of a book
        "0441013598",
        "X441013597",
        "978044101359X",
        "٩٧٨٠٤٤١٠١٣٥٩٣",  # digits, but not the ones an ISBN is made of
        "Dune",
        "-",
    ],
)
def test_invalid_isbns(text: str) -> None:
    assert not is_isbn(text)


@pytest.mark.parametrize(
    "text", ["1965", "1965-08", "1965-08-01", "2024-02-29", "0800"]
)
def test_valid_dates(text: str) -> None:
    assert is_date(text)


@pytest.mark.parametrize(
    "text",
    [
        "65",
        "19655",
        "1965-8",
        "1965-13",
        "1965-00",
        "1965-08-32",
        "2023-02-29",  # not a leap year
        "0000",
        "1965-",
        "1965/08/01",
        "01.08.1965",
        "19650801",
        "1965-W31",
        "1965-08-01T10:00",
        "1965\n",
        "١٩٦٥",
        "August 1965",
    ],
)
def test_invalid_dates(text: str) -> None:
    assert not is_date(text)


# --------------------------------------------------------- dates: no way past
@pytest.mark.parametrize("label", ["Published", "Acquired"])
@pytest.mark.parametrize("existing", [False, True], ids=["new", "edit"])
def test_a_wrong_date_is_rejected(
    library: Database, label: str, existing: bool
) -> None:
    if existing:
        library.create_book({"title": "Dune", "publication_date": "1965"})

    async def scenario(user: User) -> None:
        await user.open("/book/1" if existing else "/book/new")
        field(user, "Title").value = "Changed"
        field(user, label).value = "1.8.1965"
        user.find("Save").click()
        await user.should_see("use YYYY, YYYY-MM or YYYY-MM-DD")
        assert field(user, label).error == DATE_HINT
        titles = [b["title"] for b in library.list_books()]
        assert titles == (["Dune"] if existing else [])

        field(user, label).value = "1965-08-01"  # corrected
        user.find("Save").click()
        await user.should_see("Saved" if existing else "Book added")
        assert [b["title"] for b in library.list_books()] == ["Changed"]

    simulate(scenario)


@pytest.mark.parametrize("date", ["", "  ", "1965", "1965-08", " 1965-08-01 "])
def test_a_correct_or_empty_date_is_saved(library: Database, date: str) -> None:
    async def scenario(user: User) -> None:
        await user.open("/book/new")
        field(user, "Title").value = "Dune"
        field(user, "Published").value = date
        field(user, "Acquired").value = date
        user.find("Save").click()
        await user.should_see("Book added")

    simulate(scenario)
    book = library.get_book(1)
    assert book is not None
    assert book["publication_date"] == book["acquired_date"] == (date.strip() or None)


# ------------------------------------------------------- ISBN: only a warning
@pytest.mark.parametrize("existing", [False, True], ids=["new", "edit"])
def test_a_wrong_isbn_warns_but_is_saved(library: Database, existing: bool) -> None:
    if existing:
        library.create_book({"title": "Dune"})

    async def scenario(user: User) -> None:
        await user.open("/book/1" if existing else "/book/new")
        field(user, "Title").value = "Dune"
        field(user, "ISBN-13").value = BAD_ISBN
        user.find("Save").click()
        await user.should_see("Saved" if existing else "Book added")
        await user.should_see("The ISBN may have a typo")

        await user.open("/book/1")  # and it stays visible
        assert field(user, "ISBN-13").error == ISBN_HINT

    simulate(scenario)
    book = library.get_book(1)
    assert book is not None and book["isbn13"] == BAD_ISBN


@pytest.mark.parametrize("isbn", ["", GOOD_ISBN, "978-0-441-01359-3", "0441013597"])
def test_a_correct_or_empty_isbn_gives_no_warning(library: Database, isbn: str) -> None:
    async def scenario(user: User) -> None:
        await user.open("/book/new")
        field(user, "Title").value = "Dune"
        field(user, "ISBN-13").value = isbn
        user.find("Save").click()
        await user.should_see("Book added")
        await user.should_not_see("The ISBN may have a typo")
        assert field(user, "ISBN-13").error is None

    simulate(scenario)


# ------------------------------------------------------- when the hints appear
def test_hints_appear_on_leaving_the_field_not_while_typing(library: Database) -> None:
    async def scenario(user: User) -> None:
        await user.open("/book/new")
        for label, unfinished, hint, complete in (
            ("ISBN-13", "97804", ISBN_HINT, GOOD_ISBN),
            ("Published", "19", DATE_HINT, "1965"),
            ("Acquired", "20", DATE_HINT, "2026-12-24"),
        ):
            box = field(user, label)
            box.value = unfinished
            assert box.error is None
            on(user, box).trigger("blur")
            assert box.error == hint
            box.value = complete
            on(user, box).trigger("blur")
            assert box.error is None

    simulate(scenario)


def test_a_lookup_result_clears_old_hints(
    library: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Source(MetadataProvider):
        name, label = "source", "Source"

        def by_isbn(self, isbn: str) -> BookResult:
            return BookResult("Dune", isbn_13=isbn, year=1965, source=self.name)

    client = BookClient(cache_path=str(config.cache_path()), providers=[Source])
    monkeypatch.setattr(state, "get_client", lambda: client)

    async def scenario(user: User) -> None:
        await user.open("/book/new")
        boxes = [field(user, label) for label in ("ISBN-13", "Published")]
        for box in boxes:
            box.value = "wrong"
            on(user, box).trigger("blur")
            assert box.error

        lookup_field(user, "ISBN").value = GOOD_ISBN
        user.find("Search ISBN").click()
        await user.should_see("Use", retries=20)
        user.find("Use").click()
        await user.should_see("Filled from")
        assert [box.value for box in boxes] == [GOOD_ISBN, "1965"]
        assert [box.error for box in boxes] == [None, None]

    try:
        simulate(scenario)
    finally:
        client.close()

"""The response cache (LKP-004). No test touches the network."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from hollowshelf import config, state
from hollowshelf.book_client import (
    GoogleBooksClient,
    LookupFailed,
    MetadataProvider,
    OpenLibraryClient,
)
from hollowshelf.book_client.cache import Cache
from hollowshelf.db import Database

ISBN = "9780441013593"
DAY = 86_400
OL_ISBN = f"/isbn/{ISBN}.json"
OL_SEARCH, GOOGLE = "/search.json", "/books/v1/volumes"


class Api:
    """Answers every path with a set response and counts the requests."""

    def __init__(self, cache: Cache) -> None:
        self.cache = cache
        self.http = httpx.Client(transport=httpx.MockTransport(self._respond))
        self.answers: dict[str, tuple[int, dict]] = {}
        self.requests = 0

    def _respond(self, request: httpx.Request) -> httpx.Response:
        self.requests += 1
        status, body = self.answers.get(request.url.path, (404, {}))
        return httpx.Response(status, json=body)

    def provider[P: MetadataProvider](self, cls: type[P], **options: str) -> P:
        return cls(self.http, self.cache, options)


@pytest.fixture
def api(tmp_path: Path) -> Iterator[Api]:
    with closing(Cache(str(tmp_path / "c.db"))) as cache:
        fake = Api(cache)
        with fake.http:
            yield fake


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Seconds added to the real time; change the one item to travel."""
    offset, real = [0.0], time.time
    monkeypatch.setattr(time, "time", lambda: real() + offset[0])
    return offset


def _google_finds(title: str) -> tuple[int, dict]:
    return 200, {"items": [{"volumeInfo": {"title": title}}]}


# ------------------------------------------------------------- what was found
def test_an_answer_is_kept_for_30_days(api: Api, clock: list[float]) -> None:
    api.answers[OL_ISBN] = 200, {"title": "Dune"}
    source = api.provider(OpenLibraryClient)
    first = source.by_isbn(ISBN)
    assert first is not None and api.requests == 1

    clock[0] = 29.9 * DAY
    assert source.by_isbn(ISBN) == first
    assert api.requests == 1

    clock[0] = 30.1 * DAY
    source.by_isbn(ISBN)
    assert api.requests == 2


def test_different_questions_have_different_answers(api: Api) -> None:
    api.answers[GOOGLE] = _google_finds("Dune")
    google = api.provider(GoogleBooksClient)
    google.search("Dune", None, None, 10)
    google.search("Dune", "Frank Herbert", None, 10)
    google.search("Dune", None, "de", 10)
    api.provider(GoogleBooksClient, google_country="DE").search("Dune", None, None, 10)
    assert api.requests == 4


# ------------------------------------------------------------------ not found
@pytest.mark.parametrize(
    ("cls", "path", "answer"),
    [
        (OpenLibraryClient, OL_ISBN, (404, {})),
        (OpenLibraryClient, OL_SEARCH, (200, {"numFound": 0, "docs": []})),
        (GoogleBooksClient, GOOGLE, (200, {"kind": "books#volumes", "totalItems": 0})),
    ],
    ids=["openlibrary-isbn", "openlibrary-search", "google"],
)
def test_not_found_is_kept_for_one_day(api: Api, clock, cls, path, answer) -> None:
    api.answers[path] = answer
    source = api.provider(cls)

    def look_up() -> None:
        if path == OL_SEARCH:
            assert source.search("Dune", None, None, 10) == []
        else:
            assert source.by_isbn(ISBN) is None

    look_up()
    clock[0] = 0.9 * DAY
    look_up()
    assert api.requests == 1

    clock[0] = 1.1 * DAY
    look_up()
    assert api.requests == 2


def test_a_book_added_later_is_found_the_next_day(api: Api, clock) -> None:
    source = api.provider(OpenLibraryClient)
    assert source.by_isbn(ISBN) is None

    api.answers[OL_ISBN] = 200, {"title": "Dune"}
    clock[0] = 1.1 * DAY
    found = source.by_isbn(ISBN)
    assert found is not None and found.title == "Dune"
    clock[0] = 20 * DAY  # and from then on it is a normal answer
    source.by_isbn(ISBN)
    assert api.requests == 2


# --------------------------------------------------------------------- errors
@pytest.mark.parametrize("status", [400, 403, 429, 500, 503])
@pytest.mark.parametrize("cls", [OpenLibraryClient, GoogleBooksClient])
def test_errors_are_never_kept(api: Api, cls, status: int) -> None:
    api.answers = {OL_ISBN: (status, {}), GOOGLE: (status, {})}
    source = api.provider(cls)
    for _ in range(2):
        with pytest.raises(LookupFailed):
            source.by_isbn(ISBN)
    assert api.requests == 2


# ------------------------------------------------------------------- API key
def test_the_api_key_is_not_written_to_the_cache(api: Api, tmp_path: Path) -> None:
    api.answers[GOOGLE] = _google_finds("Dune")
    api.provider(GoogleBooksClient, google_api_key="s3cret").by_isbn(ISBN)
    rows = api.cache.db.execute("SELECT key, body FROM cache").fetchall()
    assert len(rows) == 1
    assert "s3cret" not in str(rows)

    # So a new key doesn't cost the answers collected so far.
    api.provider(GoogleBooksClient, google_api_key="other").by_isbn(ISBN)
    api.provider(GoogleBooksClient).by_isbn(ISBN)
    assert api.requests == 1


# ----------------------------------------------------------------- disposable
def test_deleting_the_cache_loses_no_data(library: Database, monkeypatch) -> None:
    monkeypatch.setattr(state, "_client", None)
    book_id = library.create_book({"title": "Dune"})
    state.get_client().close()
    assert config.cache_path().is_file()
    assert config.cache_path().parent != config.db_path().parent

    config.cache_path().unlink()
    config.cache_path().parent.rmdir()
    monkeypatch.setattr(state, "_client", None)
    state.get_client().close()
    assert config.cache_path().is_file()  # simply starts again
    assert library.get_book(book_id) is not None


# ------------------------------------------------- caches of earlier versions
def test_an_empty_answer_stored_by_an_earlier_version_is_renewed(api: Api) -> None:
    """Those were stored as they came, and would have been kept for 30 days."""
    google, library = api.provider(GoogleBooksClient), api.provider(OpenLibraryClient)

    def look_up() -> list[bool]:
        return [
            google.by_isbn(ISBN) is not None,
            google.search("Dune", None, None, 10) != [],
            library.search("Dune", None, None, 10) != [],
        ]

    assert look_up() == [False, False, False]
    old = '{"kind": "books#volumes", "totalItems": 0, "docs": []}'
    api.cache.db.execute("UPDATE cache SET body = ?", (old,))

    api.answers[GOOGLE] = _google_finds("Dune")
    api.answers[OL_SEARCH] = 200, {"docs": [{"title": "Dune"}]}
    assert look_up() == [True, True, True]

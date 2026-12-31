"""Open Library and Google Books parsers (LKP-001), run on recorded responses.

No test touches the network. How results from several sources are merged is
covered in ``test_lookup.py``; the fixtures are described in
``fixtures/lookup/README.md``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from hollowshelf.book_client import BookResult
from hollowshelf.book_client._util import parse_year
from hollowshelf.book_client.base import MetadataProvider
from hollowshelf.book_client.cache import Cache
from hollowshelf.book_client.google_books import GoogleBooksClient
from hollowshelf.book_client.openlibrary import OpenLibraryClient

FIXTURES = Path(__file__).parent / "fixtures" / "lookup"


def recorded(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class FakeApi:
    """Answers by URL path and remembers the requests; unknown paths are 404."""

    def __init__(self, cache: Cache) -> None:
        # The lambda looks ``respond`` up per request, so a test can replace it.
        transport = httpx.MockTransport(lambda request: self.respond(request))
        self.http = httpx.Client(transport=transport)
        self._cache = cache
        self.responses: dict[str, httpx.Response] = {}
        self.requests: list[httpx.Request] = []

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.responses.get(request.url.path, httpx.Response(404))

    def serve(self, path: str, body: dict) -> None:
        self.responses[path] = httpx.Response(200, json=body)

    def provider[P: MetadataProvider](self, cls: type[P], **options: str) -> P:
        return cls(self.http, self._cache, options)

    @property
    def params(self) -> dict[str, str]:
        """Query parameters of the last request."""
        return dict(self.requests[-1].url.params)


@pytest.fixture
def api(tmp_path: Path) -> Iterator[FakeApi]:
    with closing(Cache(str(tmp_path / "c.db"))) as cache:
        fake = FakeApi(cache)
        with fake.http:
            yield fake


# --------------------------------------------------------------------------- #
#  Open Library
# --------------------------------------------------------------------------- #


def test_openlibrary_isbn_english_edition(api):
    api.serve("/isbn/9780441013593.json", recorded("openlibrary_isbn_en.json"))
    api.serve("/authors/OL79034A.json", recorded("openlibrary_author.json"))

    assert api.provider(OpenLibraryClient).by_isbn("9780441013593") == BookResult(
        title="Dune",
        authors=["Frank Herbert"],
        isbn_13="9780441013593",
        isbn_10="0441013597",
        year=2005,
        publisher="Ace Books",
        language="en",
        cover_url="https://covers.openlibrary.org/b/id/15202648-L.jpg",
        thumbnail_url="https://covers.openlibrary.org/b/id/15202648-M.jpg",
        page_count=617,
        media="print",
        source="openlibrary",
    )


def test_openlibrary_isbn_german_edition(api):
    api.serve("/isbn/9783453317178.json", recorded("openlibrary_isbn_de.json"))
    api.serve("/authors/OL79034A.json", recorded("openlibrary_author.json"))

    result = api.provider(OpenLibraryClient).by_isbn("9783453317178")
    assert result is not None
    assert (result.title, result.language) == ("Der Wüstenplanet", "de")
    assert result.year == 2016  # from "Jan 11, 2016"
    assert result.media == "print"  # from "perfect paperback"


def test_openlibrary_edition_without_authors(api):
    # Some editions only name their authors on the work; the rest still counts.
    api.serve("/isbn/9780060853983.json", recorded("openlibrary_isbn_no_authors.json"))

    result = api.provider(OpenLibraryClient).by_isbn("9780060853983")
    assert result is not None
    assert (result.title, result.authors) == ("Good Omens", [])
    assert result.media == "unknown"


def test_openlibrary_author_that_fails_to_load_is_left_out(api):
    api.serve("/isbn/9780441013593.json", recorded("openlibrary_isbn_en.json"))

    result = api.provider(OpenLibraryClient).by_isbn("9780441013593")
    assert result is not None
    assert (result.title, result.authors) == ("Dune", [])


def test_openlibrary_minimal_edition(api):
    api.serve("/isbn/9780441013593.json", {"title": "Dune"})

    assert api.provider(OpenLibraryClient).by_isbn("9780441013593") == BookResult(
        title="Dune", source="openlibrary"
    )


@pytest.mark.parametrize("covers", [[], [None], [-1]])
def test_openlibrary_edition_without_a_usable_cover(api, covers):
    api.serve("/isbn/9780441013593.json", {"title": "Dune", "covers": covers})

    result = api.provider(OpenLibraryClient).by_isbn("9780441013593")
    assert result is not None
    assert (result.cover_url, result.thumbnail_url) == (None, None)


@pytest.mark.parametrize(
    "description", ["About Dune.", {"type": "/type/text", "value": "About Dune."}]
)
def test_openlibrary_description_shapes(api, description):
    api.serve("/isbn/9780441013593.json", {"title": "Dune", "description": description})

    result = api.provider(OpenLibraryClient).by_isbn("9780441013593")
    assert result is not None
    assert result.description == "About Dune."


def test_openlibrary_search_maps_each_hit(api):
    api.serve("/search.json", recorded("openlibrary_search.json"))

    results = api.provider(OpenLibraryClient).search("Dune", None, None, 10)
    assert [r.title for r in results] == [
        "Dune",
        "Dune Messiah",
        "Der Wüstenplanet – Der Herzog von Caladan",
    ]
    # Dune exists on paper and as an audiobook, so its format stays open.
    assert results[0].media == "unknown"
    assert results[2] == BookResult(
        title="Der Wüstenplanet – Der Herzog von Caladan",
        authors=["Brian Herbert", "Kevin J. Anderson", "Wilhelm Heyne Verlag"],
        isbn_13="9783453321731",
        year=2021,
        publisher="Wilhelm Heyne Verlag",
        cover_url="https://covers.openlibrary.org/b/id/15398174-L.jpg",
        thumbnail_url="https://covers.openlibrary.org/b/id/15398174-M.jpg",
        page_count=543,
        source="openlibrary",
    )


def test_openlibrary_search_tells_isbn_10_and_13_apart(api):
    # Hits list ISBNs of both lengths in no particular order.
    api.serve("/search.json", recorded("openlibrary_search.json"))
    results = api.provider(OpenLibraryClient).search("Dune", None, None, 10)
    assert [r.isbn_13 for r in results] == [
        "9780425071601",
        "9780736640183",
        "9783453321731",
    ]


def test_openlibrary_search_keeps_an_isbn_10_without_a_13(api):
    api.serve("/search.json", {"docs": [{"title": "Dune", "isbn": ["0425071804"]}]})
    [result] = api.provider(OpenLibraryClient).search("Dune", None, None, 10)
    assert (result.isbn_13, result.isbn_10) == (None, "0425071804")


def test_openlibrary_search_request(api):
    api.provider(OpenLibraryClient).search("Der Schwarm", "Schätzing", "de", 5)
    params = api.params
    assert (params["title"], params["author"]) == ("Der Schwarm", "Schätzing")
    assert (params["language"], params["limit"]) == ("ger", "5")

    api.provider(OpenLibraryClient).search("Dune", None, None, 5)
    assert not {"author", "language"} & api.params.keys()


# --------------------------------------------------------------------------- #
#  Google Books
# --------------------------------------------------------------------------- #

VOLUMES = "/books/v1/volumes"


def test_google_isbn(api):
    api.serve(VOLUMES, recorded("google_isbn.json"))

    result = api.provider(GoogleBooksClient).by_isbn("9783608937626")
    cover = (
        "https://books.google.com/books/content?id=CjDewAEACAAJ"
        "&printsec=frontcover&img=1&zoom=1&source=gbs_api"
    )
    assert result == BookResult(
        title="Die Kinder Húrins",
        authors=["J. R. R. Tolkien"],
        isbn_13="9783608937626",
        isbn_10="3608937625",
        year=2010,
        language="de",
        cover_url=cover,  # the API sends http://
        thumbnail_url=cover,
        page_count=333,
        source="google_books",
    )
    assert api.params == {"q": "isbn:9783608937626"}


def test_google_search_maps_each_hit(api):
    api.serve(VOLUMES, recorded("google_search.json"))

    results = api.provider(GoogleBooksClient).search("Eragon", None, None, 10)
    assert [r.isbn_13 for r in results] == [
        "9783641023034",
        "9783641023027",
        "9783570316443",
    ]
    first, _, boxed_set = results
    assert (first.title, first.year) == ("Eragon - Der Auftrag des Ältesten", 2009)
    assert (first.publisher, first.description) == ("cbj Verlag", "Description text.")
    # This one has no publisher, cover or description.
    assert boxed_set.authors == ["Christopher Paolini"]
    assert (boxed_set.publisher, boxed_set.cover_url) == (None, None)
    assert boxed_set.description is None


def test_google_minimal_volume(api):
    api.serve(VOLUMES, {"items": [{"volumeInfo": {"title": "Dune"}}]})
    assert api.provider(GoogleBooksClient).by_isbn("9780441013593") == BookResult(
        title="Dune", source="google_books"
    )


def test_google_search_request(api):
    google = api.provider(GoogleBooksClient, google_api_key="k", google_country="DE")
    google.search("Der Schwarm", "Schätzing", "de", 100)
    params = api.params
    assert "intitle:Der Schwarm" in params["q"]
    assert "inauthor:Schätzing" in params["q"]
    assert params["langRestrict"] == "de"
    assert params["maxResults"] == "40"  # the most the API accepts
    assert (params["key"], params["country"]) == ("k", "DE")


# --------------------------------------------------------------------------- #
#  Both
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("cls", [OpenLibraryClient, GoogleBooksClient])
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={}),
        httpx.Response(200, text="<html>not json</html>"),
        httpx.Response(404),
        httpx.Response(429, json={"error": {"code": 429}}),
        httpx.Response(503),
    ],
    ids=["empty", "not-json", "404", "429", "503"],
)
def test_no_usable_answer_means_no_result(api, cls, response):
    api.respond = lambda request: httpx.Response(
        response.status_code, content=response.content
    )
    provider = api.provider(cls)
    assert provider.search("Dune", None, None, 10) == []
    assert provider.by_isbn("9780441013593") is None


@pytest.mark.parametrize(
    ("text", "year"),
    [
        ("2005", 2005),
        ("2015-07-20", 2015),
        ("2010-05", 2010),
        ("Jan 11, 2016", 2016),
        ("20 Luglio 2026", 2026),
        ("", None),
        (None, None),
        ("n.d.", None),
    ],
)
def test_parse_year(text, year):
    assert parse_year(text) == year

"""Concurrent, progressive lookups (LKP-007). No test touches the network."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from hollowshelf.book_client import BookClient, BookResult, MetadataProvider
from hollowshelf.book_client.cache import Cache
from hollowshelf.book_client.google_books import GoogleBooksClient
from hollowshelf.book_client.openlibrary import OpenLibraryClient

WAIT = 5  # seconds before a test gives up on another thread; never reached


class First(MetadataProvider):
    """The high-priority source. Answers once ``gate`` is set."""

    name = "first"
    gate: threading.Event

    def by_isbn(self, isbn):
        assert self.gate.wait(WAIT)
        return BookResult("Dune", ["Frank Herbert"], publisher="Ace", source=self.name)

    def search(self, title, author, language, limit):
        return [self.by_isbn("")]


class Second(MetadataProvider):
    name = "second"

    def by_isbn(self, isbn):
        return BookResult(
            "dune",
            ["Frank Herbert"],
            publisher="Other",
            cover_url="https://example.test/large.jpg",
            thumbnail_url="https://example.test/small.jpg",
            page_count=412,
            source=self.name,
        )

    def search(self, title, author, language, limit):
        return [self.by_isbn(""), BookResult("Dune Messiah", source=self.name)]


class Broken(MetadataProvider):
    name = "broken"

    def by_isbn(self, isbn):
        raise KeyError("unexpected response shape")


@pytest.fixture
def gate() -> Iterator[threading.Event]:
    First.gate = threading.Event()
    yield First.gate
    First.gate.set()  # never leave a worker thread waiting


def _client(tmp_path: Path, *providers: type[MetadataProvider]) -> closing[BookClient]:
    return closing(
        BookClient(cache_path=str(tmp_path / "c.db"), providers=list(providers))
    )


def test_providers_run_at_the_same_time(tmp_path):
    barrier = threading.Barrier(2, timeout=WAIT)  # breaks unless both are inside

    class Meets(MetadataProvider):
        def by_isbn(self, isbn):
            barrier.wait()
            return BookResult("Dune")

    with _client(tmp_path, Meets, Meets) as client:
        assert client.search_by_isbn("9780441013593") is not None
    assert not barrier.broken


def test_isbn_shows_the_fast_source_then_applies_priority(tmp_path, gate):
    with _client(tmp_path, First, Second) as client:
        updates = client.iter_isbn("978-0-441-01359-3")
        [early] = next(updates)
        assert early.source == "second"

        gate.set()
        [final] = next(updates)
        assert next(updates, None) is None
    # The high-priority source wins although it answered last; gaps are filled.
    assert (final.title, final.publisher, final.source) == ("Dune", "Ace", "first")
    assert final.page_count == 412
    assert final.cover_url == "https://example.test/large.jpg"
    assert final.thumbnail_url == "https://example.test/small.jpg"
    # What was already handed out isn't changed behind the caller's back.
    assert early.publisher == "Other"


def test_title_search_is_progressive_and_merged(tmp_path, gate):
    with _client(tmp_path, First, Second) as client:
        updates = client.iter_title("Dune")
        assert [r.title for r in next(updates)] == ["dune", "Dune Messiah"]
        gate.set()
        assert [r.title for r in next(updates)] == ["Dune", "Dune Messiah"]


def test_a_failing_source_does_not_block_the_others(tmp_path):
    with _client(tmp_path, Broken, Second) as client:
        result = client.search_by_isbn("9780441013593")
    assert result is not None and result.source == "second"


def test_a_source_past_its_deadline_is_left_out(tmp_path, gate, monkeypatch):
    monkeypatch.setattr(First, "deadline", 0.1)  # its gate stays shut
    with _client(tmp_path, First, Second) as client:
        result = client.search_by_isbn("9780441013593")
    assert result is not None and result.source == "second"


def test_nothing_found(tmp_path):
    with _client(tmp_path, Broken) as client:
        assert client.search_by_isbn("9780441013593") is None


def test_cache_survives_concurrent_use(tmp_path):
    with closing(Cache(str(tmp_path / "c.db"))) as cache:

        def work(n: int) -> bool:
            cache.set(f"k{n % 7}", {"n": n % 7})
            return cache.get(f"k{n % 7}") == {"n": n % 7}

        with ThreadPoolExecutor(8) as pool:
            assert all(pool.map(work, range(200)))


def test_cache_creates_its_folder(tmp_path):
    with closing(Cache(str(tmp_path / "new" / "cache" / "c.db"))) as cache:
        cache.set("k", {"n": 1})
        assert cache.get("k") == {"n": 1}


def test_openlibrary_resolves_authors_concurrently_in_order(tmp_path):
    barrier = threading.Barrier(2, timeout=WAIT)
    authors = {"/authors/A.json": "Terry Pratchett", "/authors/B.json": "Neil Gaiman"}

    def respond(request: httpx.Request) -> httpx.Response:
        if name := authors.get(request.url.path):
            barrier.wait()
            return httpx.Response(200, json={"name": name})
        return httpx.Response(
            200,
            json={
                "title": "Good Omens",
                "authors": [{"key": "/authors/A"}, {"key": "/authors/B"}],
                "covers": [42],
            },
        )

    with (
        closing(Cache(str(tmp_path / "c.db"))) as cache,
        httpx.Client(transport=httpx.MockTransport(respond)) as http,
    ):
        result = OpenLibraryClient(http, cache).by_isbn("9780060853983")
    assert result is not None
    assert result.authors == ["Terry Pratchett", "Neil Gaiman"]
    assert result.cover_url == "https://covers.openlibrary.org/b/id/42-L.jpg"
    assert result.thumbnail_url == "https://covers.openlibrary.org/b/id/42-M.jpg"


def test_requests_use_the_providers_own_timeout(tmp_path, monkeypatch):
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request.extensions["timeout"]["read"])
        return httpx.Response(200, json={})

    monkeypatch.setattr(GoogleBooksClient, "timeout", httpx.Timeout(1.5))
    with (
        closing(Cache(str(tmp_path / "c.db"))) as cache,
        httpx.Client(transport=httpx.MockTransport(respond)) as http,
    ):
        assert GoogleBooksClient(http, cache).by_isbn("9780060853983") is None
    assert seen == [1.5]

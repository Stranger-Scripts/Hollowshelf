"""Lookups as the app makes them (LKP-002, LKP-006). No test touches the network."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterator

import httpx
import pytest
from nicegui import ui
from nicegui.testing import User
from simulation import field, lookup_field, simulate

from hollowshelf import config, state
from hollowshelf.book_client import BookClient, BookResult, MetadataProvider
from hollowshelf.db import Database


@pytest.fixture
def sent(library: Database, monkeypatch: pytest.MonkeyPatch) -> Iterator[list]:
    """Every request that would have left the computer, and on which thread."""
    requests: list[tuple[httpx.Request, threading.Thread]] = []

    def handle(transport, request: httpx.Request) -> httpx.Response:
        requests.append((request, threading.current_thread()))
        return httpx.Response(404, request=request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    monkeypatch.setattr(state, "_client", None)
    yield requests
    if state._client is not None:
        state._client.close()


# ----------------------------------------------- LKP-006: API identification
def test_every_lookup_identifies_the_app(library: Database, sent: list) -> None:
    state.get_client().search_by_isbn("9780441013593")
    state.get_client().search_by_title("Dune")

    hosts = {request.url.host for request, _ in sent}
    assert hosts == {"openlibrary.org", "www.googleapis.com"}
    agent = f"Hollowshelf/{config.APP_VERSION} (contact: test@example.com)"
    assert {request.headers["User-Agent"] for request, _ in sent} == {agent}


def test_a_changed_email_is_used_right_away(library: Database, sent: list) -> None:
    state.get_client()
    library.set_profile("Test", "new@example.com")
    state.get_client().search_by_isbn("9780441013593")
    agents = {request.headers["User-Agent"] for request, _ in sent}
    assert agents == {f"Hollowshelf/{config.APP_VERSION} (contact: new@example.com)"}


# ----------------------------------------------- LKP-002: non-blocking lookup
def test_no_request_runs_on_the_ui_thread(library: Database, sent: list) -> None:
    async def scenario(user: User) -> None:
        await user.open("/book/new")
        lookup_field(user, "ISBN").value = "9780441013593"
        lookup_field(user, "Title").value = "Dune"
        for button in ("Search ISBN", "Search title"):
            sent.clear()
            user.find(button).click()
            async with asyncio.timeout(5):
                while len(sent) < 2:  # one request per source
                    await asyncio.sleep(0.01)
            await user.should_see("No matches.")
            assert threading.current_thread() not in {thread for _, thread in sent}

    simulate(scenario)


def test_the_page_stays_usable_during_a_lookup(
    library: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = threading.Event()

    class Slow(MetadataProvider):
        name, label = "slow", "Slow"

        def by_isbn(self, isbn: str) -> BookResult:
            assert gate.wait(5)
            return BookResult("Found at last", source=self.name)

    client = BookClient(cache_path=str(config.cache_path()), providers=[Slow])
    monkeypatch.setattr(state, "get_client", lambda: client)

    async def scenario(user: User) -> None:
        await user.open("/book/new")
        await user.should_not_see(ui.spinner)
        lookup_field(user, "ISBN").value = "9780441013593"
        user.find("Search ISBN").click()
        await user.should_see(ui.spinner)  # the lookup is under way …

        field(user, "Title").value = "Something else"  # … and the form works
        user.find("Save").click()
        await user.should_see("Book added")
        assert not gate.is_set()

    try:
        simulate(scenario)
    finally:
        gate.set()
        client.close()
    assert [b["title"] for b in library.list_books()] == ["Something else"]

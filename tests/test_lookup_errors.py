"""Lookups that fail say why (LKP-003). No test touches the network."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import httpx
import pytest
from babel.messages.pofile import read_po

from hollowshelf import i18n
from hollowshelf.book_client import (
    BookClient,
    BookResult,
    FailureReason,
    GoogleBooksClient,
    LookupFailed,
    MetadataProvider,
    OpenLibraryClient,
)
from hollowshelf.book_client.cache import Cache
from hollowshelf.ui.book_form import _failure_text, _no_match_text

ISBN = "9780441013593"


class Finds(MetadataProvider):
    name, label = "finds", "Finds"

    def by_isbn(self, isbn):
        return BookResult("Dune", source=self.name)

    def search(self, title, author, language, limit):
        return [self.by_isbn("")]


class FindsNothing(MetadataProvider):
    name, label = "nothing", "Finds Nothing"

    def by_isbn(self, isbn):
        return None

    def search(self, title, author, language, limit):
        return []


class Limited(MetadataProvider):
    name, label = "limited", "Limited"

    def by_isbn(self, isbn):
        raise LookupFailed(FailureReason.RATE_LIMITED)

    def search(self, title, author, language, limit):
        raise LookupFailed(FailureReason.RATE_LIMITED)


class Buggy(MetadataProvider):
    name, label = "buggy", "Buggy"

    def by_isbn(self, isbn):
        raise KeyError("unexpected response shape")


def _raise(error: type[httpx.TransportError]) -> Callable[..., httpx.Response]:
    def respond(request: httpx.Request) -> httpx.Response:
        raise error("simulated", request=request)

    return respond


def _lookup(tmp_path: Path, *providers: type[MetadataProvider], title: bool = False):
    """Run a lookup to the end. Returns its results and the reported failures."""
    failures: list[tuple[str, FailureReason]] = []
    results: list[BookResult] = []

    def on_failure(provider: MetadataProvider, reason: FailureReason) -> None:
        failures.append((provider.label, reason))

    path = str(tmp_path / "c.db")
    with closing(BookClient(cache_path=path, providers=list(providers))) as client:
        updates = (
            client.iter_title("Dune", on_failure=on_failure)
            if title
            else client.iter_isbn(ISBN, on_failure)
        )
        for results in updates:
            pass
    return results, failures


# --------------------------------------------------------------------------- #
#  One source: from HTTP to a reason
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("cls", [OpenLibraryClient, GoogleBooksClient])
@pytest.mark.parametrize(
    ("respond", "reason"),
    [
        (_raise(httpx.ConnectError), FailureReason.UNREACHABLE),
        (_raise(httpx.ReadError), FailureReason.UNREACHABLE),
        (_raise(httpx.ConnectTimeout), FailureReason.TIMEOUT),
        (_raise(httpx.ReadTimeout), FailureReason.TIMEOUT),
        (lambda _: httpx.Response(429), FailureReason.RATE_LIMITED),
        (lambda _: httpx.Response(400), FailureReason.ERROR),
        (lambda _: httpx.Response(503), FailureReason.ERROR),
        (lambda _: httpx.Response(200, text="<html>"), FailureReason.ERROR),
    ],
    ids=["connect", "read", "slow-connect", "slow-read", "429", "400", "503", "html"],
)
def test_reason_for_each_kind_of_failure(tmp_path, cls, respond, reason):
    with (
        closing(Cache(str(tmp_path / "c.db"))) as cache,
        httpx.Client(transport=httpx.MockTransport(respond)) as http,
    ):
        provider = cls(http, cache)
        with pytest.raises(LookupFailed) as by_isbn:
            provider.by_isbn(ISBN)
        with pytest.raises(LookupFailed) as search:
            provider.search("Dune", None, None, 10)
    assert (by_isbn.value.reason, search.value.reason) == (reason, reason)


def test_a_failure_is_not_cached(tmp_path):
    answers = [
        httpx.Response(429),
        httpx.Response(200, json={"items": [{"volumeInfo": {"title": "Dune"}}]}),
    ]
    with (
        closing(Cache(str(tmp_path / "c.db"))) as cache,
        httpx.Client(transport=httpx.MockTransport(lambda _: answers.pop(0))) as http,
    ):
        google = GoogleBooksClient(http, cache)
        with pytest.raises(LookupFailed):
            google.by_isbn(ISBN)
        result = google.by_isbn(ISBN)
    assert result is not None and result.title == "Dune"


def test_the_api_key_stays_out_of_errors_and_logs(tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger="hollowshelf")
    with (
        closing(Cache(str(tmp_path / "c.db"))) as cache,
        httpx.Client(
            transport=httpx.MockTransport(lambda _: httpx.Response(429))
        ) as http,
    ):
        google = GoogleBooksClient(http, cache, {"google_api_key": "s3cret"})
        with pytest.raises(LookupFailed) as failure:
            google.by_isbn(ISBN)
    assert "s3cret" not in caplog.text
    assert "s3cret" not in str(failure.value)
    assert failure.value.__suppress_context__  # a traceback wouldn't show it either


# --------------------------------------------------------------------------- #
#  All sources: who failed
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("title", [False, True])
def test_a_failed_source_is_named_and_the_others_still_count(tmp_path, title):
    results, failures = _lookup(tmp_path, Limited, Finds, title=title)
    assert [r.title for r in results] == ["Dune"]
    assert failures == [("Limited", FailureReason.RATE_LIMITED)]


def test_no_match_is_not_a_failure(tmp_path):
    assert _lookup(tmp_path, FindsNothing) == ([], [])


def test_a_bug_in_a_provider_is_reported_as_an_error(tmp_path):
    assert _lookup(tmp_path, Buggy) == ([], [("Buggy", FailureReason.ERROR)])


def test_passing_the_deadline_is_a_timeout(tmp_path):
    gate = threading.Event()

    class Stuck(FindsNothing):
        label, deadline = "Stuck", 0.1

        def by_isbn(self, isbn):
            gate.wait(5)

    try:
        results, failures = _lookup(tmp_path, Stuck, Finds)
    finally:
        gate.set()
    assert [r.title for r in results] == ["Dune"]
    assert failures == [("Stuck", FailureReason.TIMEOUT)]


# --------------------------------------------------------------------------- #
#  What the user reads
# --------------------------------------------------------------------------- #


def test_every_reason_has_its_own_message_naming_the_source():
    texts = {_failure_text("Google Books", reason) for reason in FailureReason}
    assert len(texts) == len(FailureReason)
    assert all(text.startswith("Google Books ") for text in texts)


def test_no_match_message_mentions_when_a_source_is_missing():
    assert _no_match_text(some_failed=False) == "No matches."
    assert _no_match_text(some_failed=True) != "No matches."


def test_messages_are_translated_to_german():
    # Reads the .po source: the compiled catalog isn't in the repository.
    with (i18n.LOCALE_DIR / "de/LC_MESSAGES/hollowshelf.po").open("rb") as source:
        german = read_po(source)
    for text in (
        *(_failure_text("{source}", reason) for reason in FailureReason),
        _no_match_text(some_failed=True),
        _no_match_text(some_failed=False),
    ):
        message = german.get(text)
        assert message is not None and message.string and not message.fuzzy

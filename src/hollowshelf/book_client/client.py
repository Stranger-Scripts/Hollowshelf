"""The orchestrating client that fans queries out across providers.

``BookClient`` owns the shared HTTP client (and its User-Agent) and the SQLite
cache, then drives an ordered list of providers. All providers are queried at the
same time and the results are merged: duplicates of the same book are collapsed into one
(filling missing fields from lower-priority sources), and unique hits from each
source are kept. Order = priority — a higher-priority provider's values win when
two sources describe the same book, whichever answers first.

``iter_isbn`` and ``iter_title`` yield the merged results so far each time a
provider answers; ``search_by_isbn`` and ``search_by_title`` wait for the end.
A provider that fails is skipped; ``on_failure`` tells the caller about it, so
"nothing found" and "couldn't ask" stay apart.

Swap or extend the sources via ``providers``; per-source settings (API keys,
etc.) flow through ``options`` to every provider.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import replace
from itertools import zip_longest
from typing import Optional

import httpx

from .. import __version__
from .base import MetadataProvider
from .cache import Cache
from .errors import FailureReason, LookupFailed
from .google_books import GoogleBooksClient
from .models import BookResult
from .openlibrary import OpenLibraryClient

log = logging.getLogger(__name__)

# Told about each source that gave no answer, and why.
OnFailure = Callable[[MetadataProvider, FailureReason], None]

# Order = priority. Open Library first (good DE/EN + audiobook flags), Google
# Books second (richer descriptions, broader fallback).
DEFAULT_PROVIDERS: tuple[type[MetadataProvider], ...] = (
    OpenLibraryClient,
    GoogleBooksClient,
)

# Fields copied from a lower-priority duplicate into the kept result when the
# kept result is missing them.
_ENRICH_FIELDS = (
    "authors",
    "isbn_13",
    "isbn_10",
    "year",
    "publisher",
    "language",
    "description",
    "page_count",
)


class BookClient:
    """Metadata client combining one or more providers.

    The ``app_name``/``app_version``/``contact`` arguments build the User-Agent
    Open Library asks for, e.g. ``"Hollowshelf/1.2.3 (contact: me@example.com)"``.
    Hollowshelf passes the email the user entered on first run as ``contact``.

    ``providers`` (a list of ``MetadataProvider`` subclasses) changes the sources
    or their priority; defaults to Open Library then Google Books.

    ``options`` is a free-form dict forwarded to every provider. Recognized keys:
      - ``google_api_key``  raise the Google Books quota above the keyless limit
      - ``google_country``  ISO country code some regions need for Google Books
    """

    def __init__(
        self,
        cache_path: str = "book_cache.db",
        cache_ttl_days: int = 30,
        app_name: str = "Hollowshelf",
        app_version: str = __version__,
        contact: Optional[str] = None,
        providers: Optional[list[type[MetadataProvider]]] = None,
        options: Optional[dict] = None,
    ):
        user_agent = f"{app_name}/{app_version}"
        if contact:
            user_agent += f" (contact: {contact})"
        self.user_agent = user_agent

        self._http = httpx.Client(
            headers={"User-Agent": user_agent},
            follow_redirects=True,
        )
        self._cache = Cache(cache_path, cache_ttl_days)
        self._options = options or {}
        self.providers: list[MetadataProvider] = [
            cls(self._http, self._cache, self._options)
            for cls in (providers or DEFAULT_PROVIDERS)
        ]
        # Room for a few lookups at once, so one that is stuck on a slow
        # provider doesn't hold up the next.
        self._pool = ThreadPoolExecutor(
            max_workers=4 * len(self.providers), thread_name_prefix="lookup"
        )

    def close(self) -> None:
        # Doesn't wait: closing the HTTP client and cache makes any request
        # still running fail, and that failure is contained in its thread.
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._http.close()
        self._cache.close()

    # ----------------------------------------------------------------------- #
    #  Public API
    # ----------------------------------------------------------------------- #

    def search_by_isbn(self, isbn: str) -> Optional[BookResult]:
        """Look up a single edition by ISBN-10 or ISBN-13.

        Every provider is queried; the highest-priority hit becomes the result
        and lower-priority hits fill in any fields it's missing (description,
        page count, cover, …).
        """
        final: list[BookResult] = []
        for final in self.iter_isbn(isbn):
            pass
        return final[0] if final else None

    def iter_isbn(
        self, isbn: str, on_failure: Optional[OnFailure] = None
    ) -> Iterator[list[BookResult]]:
        """Like ``search_by_isbn``, but yield the result as it fills in.

        Each item is the complete result so far: a list of zero or one books.
        ``on_failure`` is called from the thread that runs the iterator.
        """
        isbn = isbn.replace("-", "").replace(" ", "").strip()

        def query(provider: MetadataProvider) -> list[BookResult]:
            res = provider.by_isbn(isbn)
            return [res] if res else []

        return self._query_all(query, _merge_edition, on_failure)

    def search_by_title(
        self,
        title: str,
        author: Optional[str] = None,
        language: Optional[str] = None,  # "de" / "en"
        limit: int = 10,
    ) -> list[BookResult]:
        """Search every provider and return a merged, de-duplicated candidate list.

        Results are interleaved across sources (round-robin) so each provider is
        represented within the ``limit``, and duplicates of the same book are
        collapsed onto the highest-priority copy.
        """
        final: list[BookResult] = []
        for final in self.iter_title(title, author, language, limit):
            pass
        return final

    def iter_title(
        self,
        title: str,
        author: Optional[str] = None,
        language: Optional[str] = None,
        limit: int = 10,
        on_failure: Optional[OnFailure] = None,
    ) -> Iterator[list[BookResult]]:
        """Like ``search_by_title``, but yield the merged list as it fills in.

        ``on_failure`` works as in ``iter_isbn``.
        """
        return self._query_all(
            lambda provider: provider.search(title, author, language, limit),
            lambda lists: _merge(lists, limit),
            on_failure,
        )

    # ----------------------------------------------------------------------- #
    #  Concurrent fan-out
    # ----------------------------------------------------------------------- #

    def _query_all(
        self,
        query: Callable[[MetadataProvider], list[BookResult]],
        merge: Callable[[list[list[BookResult]]], list[BookResult]],
        on_failure: Optional[OnFailure] = None,
    ) -> Iterator[list[BookResult]]:
        """Query all providers at once; yield the merged hits after each answer.

        A provider that raises or passes its deadline is reported and left out.
        """

        def failed(provider: MetadataProvider, reason: FailureReason) -> None:
            if on_failure:
                on_failure(provider, reason)

        start = time.monotonic()
        pending: dict[Future, int] = {
            self._pool.submit(query, provider): rank
            for rank, provider in enumerate(self.providers)
        }
        answers: dict[int, list[BookResult]] = {}
        while pending:
            next_deadline = min(self.providers[r].deadline for r in pending.values())
            done, _ = wait(
                pending,
                timeout=max(0.0, start + next_deadline - time.monotonic()),
                return_when=FIRST_COMPLETED,
            )
            for future in done:
                provider = self.providers[rank := pending.pop(future)]
                try:
                    answers[rank] = future.result()
                except LookupFailed as exc:  # already logged
                    failed(provider, exc.reason)
                except Exception:
                    log.exception("%s lookup failed", provider.name)
                    failed(provider, FailureReason.ERROR)
            if done:
                # Merging fills gaps in place, so work on copies: the originals
                # are merged again when the next provider answers.
                yield merge(
                    [[replace(res) for res in answers[r]] for r in sorted(answers)]
                )
            elapsed = time.monotonic() - start
            for future, rank in list(pending.items()):
                provider = self.providers[rank]
                if elapsed >= provider.deadline and not future.done():
                    log.warning(
                        "%s gave no answer within %.0f s", provider.name, elapsed
                    )
                    future.cancel()
                    del pending[future]
                    failed(provider, FailureReason.TIMEOUT)


# --------------------------------------------------------------------------- #
#  Merge / de-duplication across sources
# --------------------------------------------------------------------------- #


def _merge_edition(result_lists: list[list[BookResult]]) -> list[BookResult]:
    """All hits describe the same ISBN: fold them into the highest-priority one."""
    hits = [res for results in result_lists for res in results]
    for other in hits[1:]:
        _enrich(hits[0], other)
    return hits[:1]


def _merge(result_lists: list[list[BookResult]], limit: int) -> list[BookResult]:
    merged: list[BookResult] = []
    seen: dict[tuple, int] = {}
    for group in zip_longest(*result_lists):  # one result per source, per rank
        for res in group:
            if res is None:
                continue
            key = _dedupe_key(res)
            if key in seen:
                _enrich(merged[seen[key]], res)
                continue
            seen[key] = len(merged)
            merged.append(res)
            if len(merged) >= limit:
                return merged
    return merged


def _dedupe_key(res: BookResult) -> tuple:
    title = (res.title or "").strip().lower()
    if res.authors:
        return (title, res.authors[0].strip().lower())
    # No author to disambiguate — fall back to the year so two different books
    # that merely share a title aren't collapsed together.
    return (title, res.year)


def _enrich(keep: BookResult, other: BookResult) -> None:
    for fld in _ENRICH_FIELDS:
        if not getattr(keep, fld):
            setattr(keep, fld, getattr(other, fld))
    if not keep.cover_url:  # the thumbnail has to show the same cover
        keep.cover_url, keep.thumbnail_url = other.cover_url, other.thumbnail_url
    if keep.media == "unknown" and other.media != "unknown":
        keep.media = other.media

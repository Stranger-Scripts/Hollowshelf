"""Open Library metadata provider.

Primary source: good German/English coverage, covers, and — via the edition
endpoint's ``physical_format`` — the one place an audiobook edition is actually
flagged. Open Library asks that apps identify themselves with a descriptive
User-Agent; that header is set on the shared client by ``BookClient``.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Optional

from ._util import parse_year
from .base import MetadataProvider
from .errors import LookupFailed
from .media import detect_common_media, detect_media
from .models import BookResult

# Open Library speaks MARC language codes, not ISO-1.
_LANG_OL = {"de": "ger", "en": "eng", "ger": "ger", "eng": "eng"}
_MARC_TO_ISO = {"ger": "de", "eng": "en"}


class OpenLibraryClient(MetadataProvider):
    name = "openlibrary"
    label = "Open Library"

    def by_isbn(self, isbn: str) -> Optional[BookResult]:
        # The edition endpoint exposes `physical_format`, which is the one place
        # an audiobook ("Audio CD", "Audible Audio Edition") is actually flagged.
        data = self._get_json(f"https://openlibrary.org/isbn/{isbn}.json")
        if not data:
            return None

        authors = self._resolve_authors(data.get("authors", []))
        langs = data.get("languages", [])
        lang_code = langs[0]["key"].split("/")[-1] if langs else None
        # The list can be empty, and -1 stands for a removed cover.
        cover = next((c for c in data.get("covers") or [] if c and c > 0), None)

        return BookResult(
            title=data.get("title", "Unknown"),
            authors=authors,
            isbn_13=(data.get("isbn_13") or [None])[0],
            isbn_10=(data.get("isbn_10") or [None])[0],
            year=parse_year(data.get("publish_date")),
            publisher=(data.get("publishers") or [None])[0],
            language=_MARC_TO_ISO.get(lang_code, lang_code),
            cover_url=_cover(cover, "L"),
            thumbnail_url=_cover(cover, "M"),
            description=_text(data.get("description")),
            page_count=data.get("number_of_pages"),
            media=detect_media(data.get("physical_format"), data.get("title")),
            source=self.name,
        )

    def search(self, title, author, language, limit) -> list[BookResult]:
        params = {
            "title": title,
            "limit": limit,
            "fields": (
                "title,author_name,first_publish_year,isbn,publisher,"
                "language,cover_i,number_of_pages_median,format"
            ),
        }
        if author:
            params["author"] = author
        if language and language in _LANG_OL:
            params["language"] = _LANG_OL[language]

        data = self._get_json("https://openlibrary.org/search.json", params)
        if not data or not data.get("docs"):
            return []

        out = []
        for d in data["docs"]:
            cover_i = d.get("cover_i")
            # Every edition's ISBNs, both lengths mixed. An ISBN-10 is only used
            # when there is no ISBN-13: the two may be different editions.
            isbns = d.get("isbn") or []
            isbn_13 = next((i for i in isbns if len(i) == 13), None)
            isbn_10 = next((i for i in isbns if len(i) == 10), None)
            out.append(
                BookResult(
                    title=d.get("title", "Unknown"),
                    authors=d.get("author_name", []),
                    isbn_13=isbn_13,
                    isbn_10=None if isbn_13 else isbn_10,
                    year=d.get("first_publish_year"),
                    publisher=(d.get("publisher") or [None])[0],
                    cover_url=_cover(cover_i, "L"),
                    thumbnail_url=_cover(cover_i, "M"),
                    page_count=d.get("number_of_pages_median"),
                    media=detect_common_media(d.get("format"), d.get("title")),
                    source=self.name,
                )
            )
        return out

    def _resolve_authors(self, raw: list) -> list[str]:
        keys = [a["key"] for a in raw if isinstance(a, dict) and a.get("key")]
        if not keys:
            return []
        # One request per author, a few at a time; map() keeps their order.
        urls = [f"https://openlibrary.org{key}.json" for key in keys]
        with ThreadPoolExecutor(max_workers=min(4, len(urls))) as pool:
            records = list(pool.map(self._get_author, urls))
        return [r["name"] for r in records if r and r.get("name")]

    def _get_author(self, url: str) -> Optional[dict]:
        # A missing author isn't worth losing the whole book over.
        try:
            return self._get_json(url)
        except LookupFailed:
            return None


def _cover(cover_id, size: str) -> Optional[str]:
    """Cover URL in Open Library's S, M or L size."""
    if not cover_id:
        return None
    return f"https://covers.openlibrary.org/b/id/{cover_id}-{size}.jpg"


def _text(value) -> Optional[str]:
    # Open Library descriptions are sometimes {"type": ..., "value": "..."}.
    if isinstance(value, dict):
        return value.get("value")
    return value

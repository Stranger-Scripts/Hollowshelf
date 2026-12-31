"""Local cover images (CAT-008). No test touches the network."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from hollowshelf import config, covers, state
from hollowshelf.db import Database
from hollowshelf.ui import common

URL = "https://covers.example.test/b/id/42-L.jpg"
JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 200
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 200
GIF = b"GIF89a" + b"\0" * 200
WEBP = b"RIFF\0\0\0\0WEBP" + b"\0" * 200


def serving(content: bytes, status: int = 200) -> httpx.MockTransport:
    return httpx.MockTransport(lambda _: httpx.Response(status, content=content))


def offline(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("offline", request=request)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path / "covers"


# --------------------------------------------------------------------- storing
@pytest.mark.parametrize(
    ("image", "extension"),
    [(JPEG, ".jpg"), (PNG, ".png"), (GIF, ".gif"), (WEBP, ".webp")],
)
def test_a_cover_is_stored_under_its_real_type(folder, image, extension) -> None:
    assert covers.store(URL, folder, serving(image))

    path = covers.find(URL, folder)
    assert path is not None
    assert path.suffix == extension
    assert path.read_bytes() == image
    assert list(folder.iterdir()) == [path]  # no temporary file left


def test_a_stored_cover_is_not_downloaded_again(folder) -> None:
    covers.store(URL, folder, serving(JPEG))

    assert covers.store(URL, folder, httpx.MockTransport(offline))
    assert covers.store(f" {URL} ", folder, httpx.MockTransport(offline))


def test_redirects_are_followed(folder) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.host == "covers.example.test":
            return httpx.Response(302, headers={"Location": "https://cdn.test/42"})
        return httpx.Response(200, content=JPEG)

    assert covers.store(URL, folder, httpx.MockTransport(respond))


def test_the_email_address_is_not_sent(folder) -> None:
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["User-Agent"])
        return httpx.Response(200, content=JPEG)

    covers.store(URL, folder, httpx.MockTransport(respond))
    assert seen == [f"{config.APP_NAME}/{config.APP_VERSION}"]


@pytest.mark.parametrize(
    "transport",
    [
        httpx.MockTransport(offline),
        serving(JPEG, status=404),
        serving(b"<html>" + b" " * 200),
        serving(b"<svg xmlns='http://www.w3.org/2000/svg'>" + b" " * 200),
        serving(b"GIF89a" + b"\0" * 37),  # Open Library's "no such cover"
        serving(JPEG + b"\0" * covers.MAX_BYTES),
    ],
    ids=["offline", "404", "html", "svg", "placeholder", "too large"],
)
def test_a_failed_download_leaves_nothing_behind(folder, transport) -> None:
    assert not covers.store(URL, folder, transport)

    assert covers.find(URL, folder) is None
    assert not folder.exists() or not list(folder.iterdir())


@pytest.mark.parametrize("url", ["", "data:image/png;base64,AAAA", "file:///etc/hosts"])
def test_only_web_addresses_are_downloaded(folder, url) -> None:
    assert not covers.store(url, folder, serving(JPEG))
    assert covers.missing([url], folder) == []


def test_a_malformed_address_is_a_failure_not_a_crash(folder) -> None:
    assert not covers.store("https://example.test:port/42.jpg", folder, serving(JPEG))


# --------------------------------------------------------------- in the library
@pytest.fixture
def library(db: Database, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Database:
    monkeypatch.setenv(config.DATA_DIR_ENV, str(tmp_path))
    monkeypatch.setattr(state, "db", db)
    return db


def keep(url: str) -> None:
    assert covers.store(url, config.covers_dir(), serving(JPEG))


def test_the_local_copy_is_shown_once_it_exists(library) -> None:
    assert common.cover_source(None) == ""
    assert common.cover_source(URL) == URL

    keep(URL)
    stored = covers.find(URL, config.covers_dir())
    assert stored is not None
    assert common.cover_source(URL) == f"/covers/{stored.name}"


def test_a_cover_is_kept_while_any_book_uses_it(library) -> None:
    first = library.create_book({"title": "A", "cover_image_url": URL})
    second = library.create_book({"title": "B", "cover_image_url": URL})
    keep(URL)

    library.delete_book(first)
    common.discard_cover(URL)
    assert covers.find(URL, config.covers_dir())

    library.update_book(second, {"title": "B", "cover_image_url": URL + "?new"})
    common.discard_cover(URL)
    assert covers.find(URL, config.covers_dir()) is None


@pytest.fixture
def attempts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Run downloads in place; every URL containing "bad" fails."""
    tried: list[str] = []

    def store(url: str, folder: Path) -> bool:
        tried.append(url)
        return "bad" not in url

    async def in_place(function, *args):
        return function(*args)

    monkeypatch.setattr(covers, "store", store)
    monkeypatch.setattr(common.run, "io_bound", in_place)
    return tried


def test_startup_downloads_only_what_is_missing(library, attempts) -> None:
    folder = config.covers_dir()
    folder.mkdir()
    present, absent = URL, URL + "?absent"
    (folder / f"{covers._stem(present)}.jpg").write_bytes(JPEG)
    for url in (present, absent, absent, None):
        library.create_book({"title": "A", "cover_image_url": url})

    asyncio.run(common.store_missing_covers())
    assert attempts == [absent]


def test_startup_gives_up_after_five_failures_in_a_row(library, attempts) -> None:
    for n in range(8):
        library.create_book({"title": "A", "cover_image_url": f"{URL}?bad{n}"})

    asyncio.run(common.store_missing_covers())
    assert len(attempts) == 5

"""Local copies of cover images (CAT-008, D-021).

The library stores a cover's URL. Its image is kept as a file in
``<data dir>/covers``, named after a hash of that URL, so the two always belong
together and the database needs no extra column. A missing file is never a
problem: the image is downloaded again from the URL.

No UI imports here. Downloads block, so call ``store`` through ``run.io_bound``.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path
from typing import Optional

import httpx

from . import config

log = logging.getLogger(__name__)

MAX_BYTES = 10 * 1024 * 1024
# Open Library answers "no such cover" with 200 and a 43-byte, 1x1 pixel GIF.
MIN_BYTES = 100

_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
_DEADLINE = 20.0  # seconds for the whole download

_EXTENSIONS = (".jpg", ".png", ".gif", ".webp")

# One download at a time: polite to the servers, and two requests for the same
# cover can't get in each other's way.
_lock = threading.Lock()


def is_remote(url: Optional[str]) -> bool:
    return (url or "").strip().lower().startswith(("http://", "https://"))


def find(url: Optional[str], folder: Path) -> Path | None:
    """The local copy of the cover at ``url``, if there is one."""
    if url is None or not is_remote(url):
        return None
    stem = _stem(url)
    for extension in _EXTENSIONS:
        path = folder / (stem + extension)
        if path.is_file():
            return path
    return None


def missing(urls: Iterable[str], folder: Path) -> list[str]:
    """The URLs that should have a local copy but don't."""
    return [url for url in urls if is_remote(url) and find(url, folder) is None]


def store(
    url: str, folder: Path, transport: Optional[httpx.BaseTransport] = None
) -> bool:
    """Download the cover at ``url`` unless it is already there.

    Returns whether a local copy exists afterwards; the reason for a failure is
    only logged, because the next start tries again anyway.
    """
    if not is_remote(url):
        return False
    with _lock:
        if find(url, folder):
            return True
        try:
            image = _download(url.strip(), transport)
            _write(folder / (_stem(url) + _extension(image)), image)
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as error:
            log.warning("Cover not stored (%s): %s", url, error)
            return False
    return True


def remove(url: str, folder: Path) -> None:
    """Delete the local copy. A leftover file does no harm, so errors are ignored."""
    if path := find(url, folder):
        with suppress(OSError):
            path.unlink()


def _stem(url: str) -> str:
    return hashlib.sha256(url.strip().encode("utf-8")).hexdigest()


def _download(url: str, transport: Optional[httpx.BaseTransport]) -> bytes:
    # The URL can point anywhere, so unlike the lookups this User-Agent leaves
    # out the user's email address.
    headers = {"User-Agent": f"{config.APP_NAME}/{config.APP_VERSION}"}
    started = time.monotonic()
    image = bytearray()
    with (
        httpx.Client(
            headers=headers,
            timeout=_TIMEOUT,
            follow_redirects=True,
            transport=transport,
        ) as http,
        http.stream("GET", url) as response,
    ):
        response.raise_for_status()
        for chunk in response.iter_bytes():
            image += chunk
            if len(image) > MAX_BYTES:
                raise ValueError("the image is too large")
            if time.monotonic() - started > _DEADLINE:
                raise ValueError("the download took too long")
    if len(image) < MIN_BYTES:
        raise ValueError("the server has no image for this cover")
    return bytes(image)


def _extension(image: bytes) -> str:
    """The file type, read from the content: servers mislabel images."""
    if image.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if image.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if image.startswith(b"RIFF") and image[8:12] == b"WEBP":
        return ".webp"
    raise ValueError("not a JPEG, PNG, GIF or WebP image")


def _write(dest: Path, image: bytes) -> None:
    """Write via a temporary file, so ``dest`` only ever holds a complete image."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    try:
        partial.write_bytes(image)
        os.replace(partial, dest)
    finally:
        with suppress(OSError):
            partial.unlink()

"""Time metadata lookups (benchmark for LKP-007).

    uv run python scripts/bench_lookup.py [--runs N] [ISBN ...]

Every run starts with an empty throw-away cache (cold), then repeats the ISBN
lookup (warm). The first run also lists each HTTP request. "First" is the time
until there is a result to show, "all" the time until every source has answered.
"""

from __future__ import annotations

import argparse
import logging
import statistics
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path

from hollowshelf.book_client import BookClient, BookResult

DEFAULT_ISBNS = ["9780547928227", "9783596170951", "9780060853983"]
TITLES = [("Der Schwarm", "Schätzing", "de"), ("Project Hail Mary", None, None)]

# LKP-007 / D-020: median time to the first result, in seconds.
TARGET_COLD, TARGET_WARM = 3.0, 0.2

_log: list[tuple[float, int, str]] = []


def _req(request):
    request.extensions["t0"] = time.perf_counter()


def _resp(response):
    dt = time.perf_counter() - response.request.extensions["t0"]
    url = str(response.request.url).split("?")[0]
    _log.append((dt, response.status_code, url))


def _time(updates: Iterable[list[BookResult]]):
    """Return (seconds to first result or None, seconds to the end, results)."""
    t0 = time.perf_counter()
    first, results = None, []
    for results in updates:
        if results and first is None:
            first = time.perf_counter() - t0
    return first, time.perf_counter() - t0, results


def _report(label: str, first, total: float, results: list[BookResult]) -> None:
    shown = f"{first:.2f}s" if first is not None else "none"
    print(f"\n== {label}: first {shown}, all {total:.2f}s, {len(results)} result(s)")
    for dt, code, url in _log:
        print(f"   {dt:6.2f}s  {code}  {url}")


def _summary(label: str, times: list[float], target: float) -> None:
    if not times:
        print(f"{label}: no results")
        return
    median = statistics.median(times)
    verdict = "met" if median <= target else "MISSED"
    print(
        f"{label}: median {median:.3f}s, max {max(times):.3f}s, n={len(times)}"
        f" (target {target}s: {verdict})"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("isbns", nargs="*", default=DEFAULT_ISBNS)
    parser.add_argument("--runs", type=int, default=5)
    args = parser.parse_args()
    logging.disable(logging.WARNING)  # failed requests show up in the listing

    cold: list[float] = []
    warm: list[float] = []
    with tempfile.TemporaryDirectory() as tmp:
        for run in range(args.runs):
            client = BookClient(cache_path=str(Path(tmp) / f"bench{run}.db"))
            client._http.event_hooks = {"request": [_req], "response": [_resp]}
            try:
                for isbn in args.isbns:
                    _log.clear()
                    first, total, results = _time(client.iter_isbn(isbn))
                    if run == 0:
                        _report(f"ISBN {isbn}", first, total, results)
                    if first is not None:
                        cold.append(first)
                    first, _, _ = _time(client.iter_isbn(isbn))
                    if first is not None:
                        warm.append(first)
                if run == 0:
                    for title, author, lang in TITLES:
                        _log.clear()
                        updates = client.iter_title(title, author, lang, 8)
                        _report(f"title {title!r}", *_time(updates))
            finally:
                client.close()

    print()
    _summary("cold ISBN, first result", cold, TARGET_COLD)
    _summary("warm ISBN, first result", warm, TARGET_WARM)


if __name__ == "__main__":
    main()

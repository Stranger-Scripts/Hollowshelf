"""Tiny SQLite response cache (TTL in days).

Keying every HTTP lookup here is what keeps the app well under any informal
provider rate limits — the same ISBN or title is never fetched twice within the
TTL window. "Not found" is worth remembering too, but only for a day: the source
may add the book.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional


class Cache:
    def __init__(
        self, path: str = "book_cache.db", ttl_days: int = 30, not_found_days: int = 1
    ):
        self.ttl = ttl_days * 86_400
        self.not_found_ttl = not_found_days * 86_400
        # One connection shared by all provider threads (check_same_thread=False),
        # so every use of it goes through the lock.
        self._lock = threading.Lock()
        # The cache is disposable: its folder may be new, or deleted by the user.
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS cache "
            "(key TEXT PRIMARY KEY, ts REAL, body TEXT)"
        )
        self.db.commit()

    def get(self, key: str) -> Optional[dict]:
        """The stored answer, ``{}`` for a stored "not found", None for neither."""
        with self._lock:
            row = self.db.execute(
                "SELECT ts, body FROM cache WHERE key = ?", (key,)
            ).fetchone()
        if not row:
            return None
        ts, body = row[0], json.loads(row[1])
        if time.time() - ts > (self.ttl if body else self.not_found_ttl):
            return None
        return body

    def set(self, key: str, body: dict) -> None:
        """Store an answer; an empty ``body`` means "not found"."""
        with self._lock:
            self.db.execute(
                "INSERT OR REPLACE INTO cache VALUES (?, ?, ?)",
                (key, time.time(), json.dumps(body)),
            )
            self.db.commit()

    def close(self) -> None:
        with self._lock:
            self.db.close()

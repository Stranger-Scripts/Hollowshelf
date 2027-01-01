"""SQLite data access for Hollowshelf.

Wraps the schema you authored in ``collection_schema.sql`` (shipped inside the
package, loaded via ``config.schema_sql()``):
  * creates the database on first run and upgrades older ones on open
    (see ``migrations.py``),
  * adds a small ``app_settings`` table (name/email used for the API
    User-Agent) without touching your schema file,
  * provides book / author / genre / note CRUD,
  * runs FTS5 search across both the catalog and the reading journal.

The public API stays flat: a "book" dict is a work joined with its primary
copy (lowest ``copy_id``), and its id key is ``book_id``. The UI keeps talking
about books; only the schema and the wishlist/duplicate logic (M2) need to
know about works and copies.

All writes go through a lock because lookups run in worker threads
(``run.io_bound``) while the UI runs on the main thread.
"""

from __future__ import annotations

import re
import sqlite3
import threading
import unicodedata
from pathlib import Path
from typing import Any, Optional

from . import migrations
from .backup import BackupError

# ISO 639-1 -> display name, for the language lookup table. Extend freely.
# fmt: off
_LANG_NAMES = {
    "en": "English", "de": "German", "fr": "French", "es": "Spanish",
    "it": "Italian", "nl": "Dutch", "pt": "Portuguese", "ru": "Russian",
    "ja": "Japanese", "zh": "Chinese", "sv": "Swedish", "da": "Danish",
    "no": "Norwegian", "fi": "Finnish", "pl": "Polish", "la": "Latin",
}
# fmt: on

# Author display name expression reused across queries.
_DISPLAY = "TRIM(COALESCE(first_name,'') || ' ' || COALESCE(last_name,''))"


_WORD = re.compile(r"\w+")


def _fold(text: str) -> str:
    """Lower case without diacritics: "Bórges" -> "borges"."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _int_or_none(value: Any) -> Optional[int]:
    try:
        if value in (None, ""):
            return None
        return int(value)
    except (TypeError, ValueError):
        return None


def _float_or_none(value: Any) -> Optional[float]:
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _clean(value: Any) -> Optional[str]:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


# Everything opening a Database can raise when the file itself is the problem.
OPEN_ERRORS = (
    migrations.MigrationError,
    migrations.LibraryTooNewError,
    BackupError,
    sqlite3.Error,
    OSError,
)


class Database:
    def __init__(self, db_path: str | Path, schema_sql: str):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        migrations.upgrade(self.path, schema_sql)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._ensure_settings_table()

    # ----------------------------------------------------------------- setup
    def _ensure_settings_table(self) -> None:
        with self._lock:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS app_settings "
                "(key TEXT PRIMARY KEY, value TEXT)"
            )
            self.conn.commit()

    # -------------------------------------------------------------- settings
    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO app_settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            self.conn.commit()

    def get_profile(self) -> dict[str, str]:
        return {
            "name": self.get_setting("user_name", "") or "",
            "email": self.get_setting("user_email", "") or "",
        }

    def set_profile(self, name: str, email: str) -> None:
        self.set_setting("user_name", name.strip())
        self.set_setting("user_email", email.strip())

    def is_configured(self) -> bool:
        p = self.get_profile()
        return bool(p["name"] and p["email"])

    # ------------------------------------------------------- lookup upserts
    def _get_or_create_author(self, name: str) -> Optional[int]:
        name = (name or "").strip()
        if not name:
            return None
        parts = name.split()
        if len(parts) >= 2:
            first, last = " ".join(parts[:-1]), parts[-1]
            sort = f"{last}, {first}"
        else:
            first, last, sort = "", name, name
        row = self.conn.execute(
            "SELECT author_id FROM author WHERE sort_name = ?", (sort,)
        ).fetchone()
        if row:
            return row["author_id"]
        cur = self.conn.execute(
            "INSERT INTO author(first_name, last_name, sort_name) VALUES(?, ?, ?)",
            (first or None, last, sort),
        )
        return cur.lastrowid

    def _get_or_create_publisher(self, name: Optional[str]) -> Optional[int]:
        name = _clean(name)
        if not name:
            return None
        row = self.conn.execute(
            "SELECT publisher_id FROM publisher WHERE name = ?", (name,)
        ).fetchone()
        if row:
            return row["publisher_id"]
        cur = self.conn.execute("INSERT INTO publisher(name) VALUES(?)", (name,))
        return cur.lastrowid

    def _get_or_create_genre(self, name: Optional[str]) -> Optional[int]:
        name = _clean(name)
        if not name:
            return None
        row = self.conn.execute(
            "SELECT genre_id FROM genre WHERE name = ?", (name,)
        ).fetchone()
        if row:
            return row["genre_id"]
        cur = self.conn.execute("INSERT INTO genre(name) VALUES(?)", (name,))
        return cur.lastrowid

    def _get_or_create_series(self, name: Optional[str]) -> Optional[int]:
        name = _clean(name)
        if not name:
            return None
        row = self.conn.execute(
            "SELECT series_id FROM series WHERE name = ?", (name,)
        ).fetchone()
        if row:
            return row["series_id"]
        cur = self.conn.execute("INSERT INTO series(name) VALUES(?)", (name,))
        return cur.lastrowid

    def _get_or_create_language(self, code: Optional[str]) -> Optional[int]:
        code = _clean(code)
        if not code:
            return None
        code = code.lower()
        row = self.conn.execute(
            "SELECT language_id FROM language WHERE code = ?", (code,)
        ).fetchone()
        if row:
            return row["language_id"]
        name = _LANG_NAMES.get(code, code.upper())
        # name is UNIQUE in the schema; fall back if it already exists.
        existing = self.conn.execute(
            "SELECT language_id FROM language WHERE name = ?", (name,)
        ).fetchone()
        if existing:
            return existing["language_id"]
        cur = self.conn.execute(
            "INSERT INTO language(name, code) VALUES(?, ?)", (name, code)
        )
        return cur.lastrowid

    # -------------------------------------------------------------- book CRUD
    def create_book(self, data: dict) -> int:
        # As a context manager the connection commits, or rolls back on an
        # error: a rejected item must not be saved in part by the next commit.
        with self._lock, self.conn:
            return self._upsert_book(None, data)

    def update_book(self, book_id: int, data: dict) -> None:
        with self._lock, self.conn:
            self._upsert_book(book_id, data)

    def delete_book(self, book_id: int) -> None:
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM work WHERE work_id = ?", (book_id,))

    def _upsert_book(self, work_id: Optional[int], d: dict) -> int:
        work_fields = {
            "title": (_clean(d.get("title")) or "Untitled"),
            "subtitle": _clean(d.get("subtitle")),
            "isbn13": _clean(d.get("isbn13")),
            "publication_date": _clean(d.get("publication_date")),
            "publisher_id": self._get_or_create_publisher(d.get("publisher")),
            "language_id": self._get_or_create_language(d.get("language")),
            "series_id": self._get_or_create_series(d.get("series")),
            "series_position": _float_or_none(d.get("series_position")),
            "description": _clean(d.get("description")),
            "cover_image_url": _clean(d.get("cover_image_url")),
            "read_status": d.get("read_status") or "unread",
            "rating": _int_or_none(d.get("rating")),
            "review": _clean(d.get("review")),
        }
        copy_fields = {
            "format": d.get("format") or "physical",
            "page_count": _int_or_none(d.get("page_count")),
            "duration_minutes": _int_or_none(d.get("duration_minutes")),
            "file_format": _clean(d.get("file_format")),
            "location": _clean(d.get("location")),
            "acquired_date": _clean(d.get("acquired_date")),
        }

        if work_id is None:
            cols = ", ".join(work_fields)
            placeholders = ", ".join("?" for _ in work_fields)
            cur = self.conn.execute(
                f"INSERT INTO work ({cols}) VALUES ({placeholders})",
                tuple(work_fields.values()),
            )
            work_id = cur.lastrowid
        else:
            assignments = ", ".join(f"{k} = ?" for k in work_fields)
            self.conn.execute(
                f"UPDATE work SET {assignments}, updated_at = datetime('now') "
                "WHERE work_id = ?",
                (*work_fields.values(), work_id),
            )

        # The flat form edits the primary copy; create it if there is none yet
        # (that is also how a wishlist work will become owned, WISH-003).
        primary = self.conn.execute(
            "SELECT copy_id FROM copy WHERE work_id = ? ORDER BY copy_id LIMIT 1",
            (work_id,),
        ).fetchone()
        if primary:
            assignments = ", ".join(f"{k} = ?" for k in copy_fields)
            self.conn.execute(
                f"UPDATE copy SET {assignments} WHERE copy_id = ?",
                (*copy_fields.values(), primary["copy_id"]),
            )
        else:
            cols = ", ".join(copy_fields)
            placeholders = ", ".join("?" for _ in copy_fields)
            self.conn.execute(
                f"INSERT INTO copy (work_id, {cols}) VALUES (?, {placeholders})",
                (work_id, *copy_fields.values()),
            )

        # Authors (role 'author') — rebuild the junction rows.
        self.conn.execute(
            "DELETE FROM work_author WHERE work_id = ? AND role = 'author'",
            (work_id,),
        )
        for i, name in enumerate(d.get("authors") or [], start=1):
            aid = self._get_or_create_author(name)
            if aid:
                self.conn.execute(
                    "INSERT OR IGNORE INTO work_author"
                    "(work_id, author_id, role, author_order) VALUES(?, ?, 'author', ?)",
                    (work_id, aid, i),
                )

        # Narrators (role 'narrator') — optional, mostly for audiobooks.
        self.conn.execute(
            "DELETE FROM work_author WHERE work_id = ? AND role = 'narrator'",
            (work_id,),
        )
        for i, name in enumerate(d.get("narrators") or [], start=1):
            aid = self._get_or_create_author(name)
            if aid:
                self.conn.execute(
                    "INSERT OR IGNORE INTO work_author"
                    "(work_id, author_id, role, author_order) VALUES(?, ?, 'narrator', ?)",
                    (work_id, aid, i),
                )

        # Genres.
        self.conn.execute("DELETE FROM work_genre WHERE work_id = ?", (work_id,))
        for name in d.get("genres") or []:
            gid = self._get_or_create_genre(name)
            if gid:
                self.conn.execute(
                    "INSERT OR IGNORE INTO work_genre(work_id, genre_id) VALUES(?, ?)",
                    (work_id, gid),
                )

        return work_id

    # ------------------------------------------------------------- book reads
    def list_books(
        self,
        search: Optional[str] = None,
        status: Optional[str] = None,
        fmt: Optional[str] = None,
    ) -> list[dict]:
        """The owned books: by title, or best match first when searching."""
        where, params = [], []
        ids: Optional[list[int]] = None
        if search and search.strip():
            ids = self._search_ids(search.strip())
            if not ids:
                return []
        if status:
            where.append("b.read_status = ?")
            params.append(status)
        if fmt:
            # Any copy in that format counts, not just the primary one.
            where.append(
                "EXISTS (SELECT 1 FROM copy WHERE work_id = b.work_id AND format = ?)"
            )
            params.append(fmt)

        # The library lists owned works only (the INNER JOIN on the primary
        # copy drops copy-less wishlist works, WISH-002 builds on that).
        sql = f"""
            SELECT b.work_id AS book_id, b.title, b.subtitle, c.format,
                   b.read_status, b.rating, b.publication_date, b.series_position,
                   COALESCE((
                       SELECT GROUP_CONCAT(name, ', ') FROM (
                           SELECT {_DISPLAY} AS name
                           FROM work_author wa
                           JOIN author a ON a.author_id = wa.author_id
                           WHERE wa.work_id = b.work_id AND wa.role = 'author'
                           ORDER BY wa.author_order
                       )
                   ), '') AS authors,
                   s.name AS series
            FROM work b
            JOIN copy c ON c.copy_id = (
                SELECT MIN(copy_id) FROM copy WHERE work_id = b.work_id
            )
            LEFT JOIN series s ON s.series_id = b.series_id
        """
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY b.title COLLATE NOCASE"
        books = [dict(r) for r in self.conn.execute(sql, params)]
        if ids is None:
            return books
        position = {work_id: i for i, work_id in enumerate(ids)}
        found = [book for book in books if book["book_id"] in position]
        return sorted(found, key=lambda book: position[book["book_id"]])

    def get_book(self, book_id: int) -> Optional[dict]:
        row = self.conn.execute(
            """
            SELECT b.*, b.work_id AS book_id,
                   p.name AS publisher, l.code AS language, s.name AS series,
                   c.format, c.page_count, c.duration_minutes, c.file_format,
                   c.location, c.acquired_date
            FROM work b
            LEFT JOIN copy c ON c.copy_id = (
                SELECT MIN(copy_id) FROM copy WHERE work_id = b.work_id
            )
            LEFT JOIN publisher p ON p.publisher_id = b.publisher_id
            LEFT JOIN language  l ON l.language_id  = b.language_id
            LEFT JOIN series    s ON s.series_id    = b.series_id
            WHERE b.work_id = ?
            """,
            (book_id,),
        ).fetchone()
        if not row:
            return None
        book = dict(row)
        book["authors"] = self._roles(book_id, "author")
        book["narrators"] = self._roles(book_id, "narrator")
        book["genres"] = [
            r["name"]
            for r in self.conn.execute(
                "SELECT g.name FROM genre g "
                "JOIN work_genre wg ON wg.genre_id = g.genre_id "
                "WHERE wg.work_id = ? ORDER BY g.name",
                (book_id,),
            )
        ]
        return book

    def cover_urls(self) -> list[str]:
        """Every cover URL in use, each one once."""
        return [
            r["cover_image_url"]
            for r in self.conn.execute(
                "SELECT DISTINCT cover_image_url FROM work "
                "WHERE cover_image_url IS NOT NULL"
            )
        ]

    def list_copies(self, work_id: int) -> list[dict]:
        return [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM copy WHERE work_id = ? ORDER BY copy_id",
                (work_id,),
            )
        ]

    def _roles(self, work_id: int, role: str) -> list[str]:
        return [
            r["display"]
            for r in self.conn.execute(
                f"SELECT {_DISPLAY} AS display FROM author a "
                "JOIN work_author wa ON wa.author_id = a.author_id "
                "WHERE wa.work_id = ? AND wa.role = ? ORDER BY wa.author_order",
                (work_id, role),
            )
        ]

    # ------------------------------------------------------- reading journal
    def list_notes(self, book_id: int) -> list[dict]:
        return [
            dict(r)
            for r in self.conn.execute(
                "SELECT * FROM work_note WHERE work_id = ? "
                "ORDER BY note_date DESC, note_id DESC",
                (book_id,),
            )
        ]

    def add_note(self, book_id: int, entry_type: str, content: str) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO work_note(work_id, entry_type, content) VALUES(?, ?, ?)",
                (book_id, entry_type, content),
            )

    def delete_note(self, note_id: int) -> None:
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM work_note WHERE note_id = ?", (note_id,))

    # --------------------------------------------------------------- search
    def _search_ids(self, query: str) -> list[int]:
        """Ids of the books matching every word of the query, best first.

        Books whose author matches come first (by title), then the other catalog
        hits by relevance, then books that only match in a journal note.
        """
        if not re.search(r"\w", query):
            return self._like_ids(query)
        try:
            catalog = self._ids(
                "SELECT rowid FROM work_fts WHERE work_fts MATCH ? "
                "ORDER BY bm25(work_fts, 10.0, 4.0, 1.0, 6.0)",
                self._fts_match(query),
            )
            notes = self._ids(
                "SELECT n.work_id FROM note_fts "
                "JOIN work_note n ON n.note_id = note_fts.rowid "
                "WHERE note_fts MATCH ? ORDER BY rank",
                self._fts_match(query),
            )
            by_author = self._author_ids(query)
        except sqlite3.OperationalError:
            # Malformed FTS expression — fall back to a forgiving LIKE scan.
            return self._like_ids(query)
        return list(dict.fromkeys(by_author + catalog + notes))

    def _ids(self, sql: str, *params: str) -> list[int]:
        return [row[0] for row in self.conn.execute(sql, params)]

    def _author_ids(self, query: str) -> list[int]:
        """Books where an author's name matches, alone or together with the texts.

        Names aren't in the full-text index, which covers one table. There are
        few enough of them to compare here, by the same rules: from the start of
        a word, ignoring case and diacritics.
        """
        names: dict[int, list[str]] = {}
        for work_id, name in self.conn.execute(
            f"SELECT wa.work_id, {_DISPLAY} FROM work_author wa "
            "JOIN author a ON a.author_id = wa.author_id "
            "JOIN work w ON w.work_id = wa.work_id "
            "WHERE wa.role = 'author' ORDER BY w.title COLLATE NOCASE"
        ):
            names.setdefault(work_id, []).extend(_WORD.findall(_fold(name)))

        found: Optional[set[int]] = None
        any_author: set[int] = set()
        for word in _WORD.findall(query):
            start = _fold(word)
            authors = {
                work_id
                for work_id, parts in names.items()
                if any(part.startswith(start) for part in parts)
            }
            any_author |= authors
            texts = self._ids(
                "SELECT rowid FROM work_fts WHERE work_fts MATCH ?",
                self._fts_match(word),
            )
            hits = authors.union(texts)
            found = hits if found is None else found & hits
        matches = (found or set()) & any_author
        return [work_id for work_id in names if work_id in matches]

    def _like_ids(self, query: str) -> list[int]:
        escaped = re.sub(r"([\\%_])", r"\\\1", query)
        like = f"%{escaped}%"
        return self._ids(
            "SELECT work_id FROM work WHERE title LIKE ? ESCAPE '\\' "
            "OR description LIKE ? ESCAPE '\\' OR review LIKE ? ESCAPE '\\'",
            like,
            like,
            like,
        )

    @staticmethod
    def _fts_match(query: str) -> str:
        """Turn free text into a safe FTS5 prefix query (implicit AND)."""
        return " ".join(f'"{word}"*' for word in _WORD.findall(query))

    def close(self) -> None:
        self.conn.close()

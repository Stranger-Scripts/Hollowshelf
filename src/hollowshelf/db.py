"""SQLite data access for Hollowshelf.

Wraps the schema you authored in ``collection_schema.sql`` (shipped inside the
package, loaded via ``config.schema_sql()``):
  * auto-initialises the database from that schema on first run,
  * converts a pre-D-018 flat database (one ``book`` row per owned item) to
    the work/copy split in place, after writing a backup file,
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
from contextlib import closing
from pathlib import Path
from typing import Any, Optional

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


def copy_database(src: str | Path, dest: str | Path) -> None:
    """Copy a SQLite database with the backup API (safe against open writers).

    ``closing`` matters: a connection's own ``with`` block only ends the
    transaction, and Windows refuses to move or delete a file still open.
    """
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(src)) as source,
        closing(sqlite3.connect(dest)) as target,
    ):
        source.backup(target)


class Database:
    def __init__(self, db_path: str | Path, schema_sql: str):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        if self._has_table("book") and not self._has_table("work"):
            self._convert_flat_to_split(schema_sql)
        elif not self._has_table("work"):
            self._init_schema(schema_sql)
        self._ensure_settings_table()

    # ----------------------------------------------------------------- setup
    def _has_table(self, name: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        return row is not None

    def _init_schema(self, schema_sql: str) -> None:
        with self._lock:
            self.conn.executescript(schema_sql)
            self.conn.commit()

    def _convert_flat_to_split(self, schema_sql: str) -> None:
        """One-off, in-place conversion of a pre-D-018 flat database.

        The old tables are renamed out of the way, the canonical schema is
        applied (so converted and fresh databases can never drift apart),
        the data is copied over — one ``work`` plus one ``copy`` per old
        ``book`` row, with the FTS triggers rebuilding the indexes — and the
        old tables are dropped. Runs in a single transaction; a backup file
        is written next to the database first. DATA-002 will formalise this
        into versioned migrations.
        """
        backup = self.path.with_name(self.path.name + ".pre-split.bak")
        copy_database(self.path, backup)

        old_tables = (
            "language", "publisher", "series", "author", "genre",
            "book", "book_author", "book_genre", "book_note",
        )  # fmt: skip
        renames = "\n".join(f"ALTER TABLE {t} RENAME TO old_{t};" for t in old_tables)
        script = f"""
            BEGIN;
            DROP TRIGGER book_fts_ai; DROP TRIGGER book_fts_ad; DROP TRIGGER book_fts_au;
            DROP TRIGGER note_fts_ai; DROP TRIGGER note_fts_ad; DROP TRIGGER note_fts_au;
            DROP TABLE book_fts;
            DROP TABLE note_fts;
            {renames}

            {schema_sql}

            INSERT INTO language  SELECT * FROM old_language;
            INSERT INTO publisher SELECT * FROM old_publisher;
            INSERT INTO series    SELECT * FROM old_series;
            INSERT INTO author    SELECT * FROM old_author;
            INSERT INTO genre     SELECT * FROM old_genre;

            INSERT INTO work (work_id, title, subtitle, isbn13, publication_date,
                              publisher_id, language_id, series_id, series_position,
                              description, cover_image_url, read_status, rating,
                              review, created_at, updated_at)
            SELECT book_id, title, subtitle, isbn13, publication_date,
                   publisher_id, language_id, series_id, series_position,
                   description, cover_image_url, read_status, rating,
                   review, created_at, updated_at
            FROM old_book;

            INSERT INTO copy (work_id, format, page_count, duration_minutes,
                              file_format, location, acquired_date, created_at)
            SELECT book_id, format, page_count, duration_minutes,
                   file_format, location, acquired_date, created_at
            FROM old_book;

            INSERT INTO work_author (work_id, author_id, role, author_order)
            SELECT book_id, author_id, role, author_order FROM old_book_author;

            INSERT INTO work_genre (work_id, genre_id)
            SELECT book_id, genre_id FROM old_book_genre;

            INSERT INTO work_note (note_id, work_id, note_date, entry_type, content)
            SELECT note_id, book_id, note_date, entry_type, content FROM old_book_note;

            DROP TABLE old_book_note;
            DROP TABLE old_book_genre;
            DROP TABLE old_book_author;
            DROP TABLE old_book;
            DROP TABLE old_genre;
            DROP TABLE old_author;
            DROP TABLE old_series;
            DROP TABLE old_publisher;
            DROP TABLE old_language;
            COMMIT;
        """
        with self._lock:
            self.conn.executescript(script)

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
        with self._lock:
            book_id = self._upsert_book(None, data)
            self.conn.commit()
        return book_id

    def update_book(self, book_id: int, data: dict) -> None:
        with self._lock:
            self._upsert_book(book_id, data)
            self.conn.commit()

    def delete_book(self, book_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM work WHERE work_id = ?", (book_id,))
            self.conn.commit()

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
        where, params = [], []
        if search and search.strip():
            ids = self._fts_ids(search.strip())
            if not ids:
                return []
            where.append(f"b.work_id IN ({', '.join('?' * len(ids))})")
            params += ids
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
                   COALESCE(GROUP_CONCAT(
                       CASE WHEN wa.role = 'author' THEN {_DISPLAY} END, ', '
                   ), '') AS authors,
                   s.name AS series
            FROM work b
            JOIN copy c ON c.copy_id = (
                SELECT MIN(copy_id) FROM copy WHERE work_id = b.work_id
            )
            LEFT JOIN work_author wa ON wa.work_id = b.work_id
            LEFT JOIN author a       ON a.author_id = wa.author_id
            LEFT JOIN series s       ON s.series_id = b.series_id
        """
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " GROUP BY b.work_id ORDER BY b.title COLLATE NOCASE"
        return [dict(r) for r in self.conn.execute(sql, params)]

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
        with self._lock:
            self.conn.execute(
                "INSERT INTO work_note(work_id, entry_type, content) VALUES(?, ?, ?)",
                (book_id, entry_type, content),
            )
            self.conn.commit()

    def delete_note(self, note_id: int) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM work_note WHERE note_id = ?", (note_id,))
            self.conn.commit()

    # --------------------------------------------------------------- search
    def _fts_ids(self, query: str) -> list[int]:
        """Book ids matching the query across catalog + notes, best first."""
        match = self._fts_match(query)
        ids: list[int] = []
        seen: set[int] = set()
        try:
            catalog = self.conn.execute(
                "SELECT w.work_id AS book_id FROM work_fts "
                "JOIN work w ON w.work_id = work_fts.rowid "
                "WHERE work_fts MATCH ? "
                "ORDER BY bm25(work_fts, 10.0, 4.0, 1.0, 6.0)",
                (match,),
            )
            for r in catalog:
                if r["book_id"] not in seen:
                    seen.add(r["book_id"])
                    ids.append(r["book_id"])
            notes = self.conn.execute(
                "SELECT n.work_id AS book_id FROM note_fts "
                "JOIN work_note n ON n.note_id = note_fts.rowid "
                "WHERE note_fts MATCH ? ORDER BY rank",
                (match,),
            )
            for r in notes:
                if r["book_id"] not in seen:
                    seen.add(r["book_id"])
                    ids.append(r["book_id"])
        except sqlite3.OperationalError:
            # Malformed FTS expression — fall back to a forgiving LIKE scan.
            like = f"%{query}%"
            for r in self.conn.execute(
                "SELECT work_id AS book_id FROM work "
                "WHERE title LIKE ? OR description LIKE ? OR review LIKE ?",
                (like, like, like),
            ):
                if r["book_id"] not in seen:
                    seen.add(r["book_id"])
                    ids.append(r["book_id"])
        return ids

    @staticmethod
    def _fts_match(query: str) -> str:
        """Turn free text into a safe FTS5 prefix query (implicit AND)."""
        tokens = re.findall(r"\w+", query, flags=re.UNICODE)
        if not tokens:
            return '""'
        return " ".join(f'"{t}"*' for t in tokens)

    def close(self) -> None:
        self.conn.close()

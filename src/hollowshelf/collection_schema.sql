-- ============================================================
-- Personal Book Collection — SQLite schema (work/copy split, D-018)
-- With FTS5 full-text search.
-- ============================================================
-- A `work` is a title: metadata, review, rating, journal. A `copy` is one
-- owned item of that work: format, location, acquired date. Two formats of
-- the same title = one work with two copies. A wishlist entry (WISH-*) is a
-- work with no copy; "got it" simply adds the first copy.
--
-- This file is schema version 1 (PRAGMA user_version). Later changes are
-- migrations, never edits to this file — see migrations.py, which also converts
-- the older flat schema (version 0, one `book` row per owned item).
--
-- Enable foreign keys on every connection:
PRAGMA foreign_keys = ON;
PRAGMA user_version = 1;

-- ---------- Lookup / reference tables ----------

CREATE TABLE language (
    language_id   INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    code          TEXT UNIQUE                -- ISO 639-1, e.g. 'en', 'de'
);

CREATE TABLE publisher (
    publisher_id  INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    website       TEXT,
    country       TEXT
);

CREATE TABLE series (
    series_id     INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    total_planned INTEGER                    -- books planned in the series, if known
);

CREATE TABLE author (
    author_id     INTEGER PRIMARY KEY,
    first_name    TEXT,
    last_name     TEXT,
    sort_name     TEXT,                       -- e.g. 'Le Guin, Ursula K.' for sorting
    biography     TEXT,
    birth_date    TEXT,                        -- ISO8601 'YYYY-MM-DD'
    nationality   TEXT
);

CREATE TABLE genre (
    genre_id      INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE
);


-- ---------- Core: the title ----------

CREATE TABLE work (
    work_id          INTEGER PRIMARY KEY,
    title            TEXT NOT NULL,
    subtitle         TEXT,
    isbn13           TEXT,                     -- reference ISBN (from lookup/scan); a
                                               -- wishlist work keeps it with no copy.
                                               -- NOT unique: may be null for some ebooks/audio

    publication_date TEXT,                     -- ISO8601
    publisher_id     INTEGER REFERENCES publisher(publisher_id),
    language_id      INTEGER REFERENCES language(language_id),

    -- series placement
    series_id        INTEGER REFERENCES series(series_id),
    series_position  REAL,                     -- REAL so 1.5 works for novellas

    description      TEXT,                      -- markdown OK; rendered in-app
    cover_image_url  TEXT,

    -- personal metadata (you read and rate the work, whichever copy)
    read_status      TEXT NOT NULL DEFAULT 'unread'
                      CHECK (read_status IN ('unread','reading','read','dnf','reference')),
    rating           INTEGER CHECK (rating BETWEEN 1 AND 5),
    review           TEXT,                      -- the single canonical review (D-019);
                                               -- see work_note for the dated journal

    created_at       TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at       TEXT NOT NULL DEFAULT (datetime('now'))
);


-- ---------- Core: one owned item of a work ----------

CREATE TABLE copy (
    copy_id          INTEGER PRIMARY KEY,
    work_id          INTEGER NOT NULL REFERENCES work(work_id) ON DELETE CASCADE,
    format           TEXT NOT NULL
                      CHECK (format IN ('physical','ebook','audiobook')),

    -- format-specific fields (leave the irrelevant ones NULL)
    page_count       INTEGER,                  -- physical / ebook
    duration_minutes INTEGER,                  -- audiobook
    file_format      TEXT,                     -- 'EPUB','PDF','MP3','M4B'... for ebook/audio

    -- where it physically / digitally lives
    location         TEXT,                     -- 'Shelf B3', 'Kindle', 'Audible', '/media/books/...'
    acquired_date    TEXT,

    created_at       TEXT NOT NULL DEFAULT (datetime('now'))
);


-- ---------- Many-to-many junctions ----------

CREATE TABLE work_author (
    work_id       INTEGER NOT NULL REFERENCES work(work_id)   ON DELETE CASCADE,
    author_id     INTEGER NOT NULL REFERENCES author(author_id) ON DELETE CASCADE,
    role          TEXT NOT NULL DEFAULT 'author'
                  CHECK (role IN ('author','editor','translator','narrator','illustrator')),
    author_order  INTEGER DEFAULT 1,           -- ordering of authors on the cover
    PRIMARY KEY (work_id, author_id, role)
);

CREATE TABLE work_genre (
    work_id       INTEGER NOT NULL REFERENCES work(work_id)  ON DELETE CASCADE,
    genre_id      INTEGER NOT NULL REFERENCES genre(genre_id) ON DELETE CASCADE,
    PRIMARY KEY (work_id, genre_id)
);


-- ---------- Timestamped reading journal ----------
-- Many dated markdown notes per work. Per D-019: `work.review` is the single
-- canonical review; entries here with entry_type='review' are dated reviews
-- per read-through, so re-reads build a history.
CREATE TABLE work_note (
    note_id     INTEGER PRIMARY KEY,
    work_id     INTEGER NOT NULL REFERENCES work(work_id) ON DELETE CASCADE,
    note_date   TEXT NOT NULL DEFAULT (datetime('now')),
    entry_type  TEXT NOT NULL DEFAULT 'note'
                CHECK (entry_type IN ('note','review','quote','progress')),
    content     TEXT NOT NULL                  -- markdown
);


-- ---------- Helpful indexes ----------
CREATE INDEX idx_work_title  ON work(title);
CREATE INDEX idx_work_status ON work(read_status);
CREATE INDEX idx_work_series ON work(series_id);
CREATE INDEX idx_copy_work   ON copy(work_id);
CREATE INDEX idx_copy_format ON copy(format);
CREATE INDEX idx_wa_author   ON work_author(author_id);
CREATE INDEX idx_wg_genre    ON work_genre(genre_id);


-- ============================================================
-- FULL-TEXT SEARCH (FTS5)
-- ============================================================
-- External-content tables: the index points back at the real rows and
-- stores no copy of the text. Triggers below keep the index in sync.
--
-- Tokenizer: 'porter unicode61 remove_diacritics 2'
--   - porter            -> English stemming (review ~ reviewing ~ reviews)
--   - unicode61         -> Unicode-aware word splitting
--   - remove_diacritics -> "Borges" matches "Bórges"
-- German search quality is OD-4 (M3): porter is English-only.

-- --- Catalog text (title / subtitle / description / review) ---
CREATE VIRTUAL TABLE work_fts USING fts5(
    title, subtitle, description, review,
    content='work',
    content_rowid='work_id',
    tokenize='porter unicode61 remove_diacritics 2'
);

CREATE TRIGGER work_fts_ai AFTER INSERT ON work BEGIN
    INSERT INTO work_fts(rowid, title, subtitle, description, review)
    VALUES (new.work_id, new.title, new.subtitle, new.description, new.review);
END;

CREATE TRIGGER work_fts_ad AFTER DELETE ON work BEGIN
    INSERT INTO work_fts(work_fts, rowid, title, subtitle, description, review)
    VALUES ('delete', old.work_id, old.title, old.subtitle, old.description, old.review);
END;

CREATE TRIGGER work_fts_au AFTER UPDATE ON work BEGIN
    INSERT INTO work_fts(work_fts, rowid, title, subtitle, description, review)
    VALUES ('delete', old.work_id, old.title, old.subtitle, old.description, old.review);
    INSERT INTO work_fts(rowid, title, subtitle, description, review)
    VALUES (new.work_id, new.title, new.subtitle, new.description, new.review);
END;

-- --- Reading-journal notes ---
CREATE VIRTUAL TABLE note_fts USING fts5(
    content,
    content='work_note',
    content_rowid='note_id',
    tokenize='porter unicode61 remove_diacritics 2'
);

CREATE TRIGGER note_fts_ai AFTER INSERT ON work_note BEGIN
    INSERT INTO note_fts(rowid, content) VALUES (new.note_id, new.content);
END;

CREATE TRIGGER note_fts_ad AFTER DELETE ON work_note BEGIN
    INSERT INTO note_fts(note_fts, rowid, content) VALUES ('delete', old.note_id, old.content);
END;

CREATE TRIGGER note_fts_au AFTER UPDATE ON work_note BEGIN
    INSERT INTO note_fts(note_fts, rowid, content) VALUES ('delete', old.note_id, old.content);
    INSERT INTO note_fts(rowid, content) VALUES (new.note_id, new.content);
END;

-- --- Maintenance ---
-- Rebuild an index from its source table (run after a bulk import, or to
-- repair drift). Safe to run anytime:
--     INSERT INTO work_fts(work_fts) VALUES('rebuild');
--     INSERT INTO note_fts(note_fts) VALUES('rebuild');


-- ============================================================
-- Example queries | Note to myself
-- ============================================================

-- FTS5 query syntax cheatsheet (goes in the MATCH string):
--   dragon            -> word
--   "unreliable narrator"   -> exact phrase
--   narr*             -> prefix match
--   ghost AND ship    -> boolean (also OR, NOT)
--   title:dune        -> restrict to one column

-- Search the catalog, best matches first, title weighted highest:
--   SELECT w.work_id, w.title
--   FROM work_fts
--   JOIN work w ON w.work_id = work_fts.rowid
--   WHERE work_fts MATCH 'dragon'
--   ORDER BY bm25(work_fts, 10.0, 4.0, 1.0, 6.0);   -- title, subtitle, description, review

-- Search notes, returning a highlighted snippet of context:
--   SELECT n.work_id,
--          snippet(note_fts, 0, '[', ']', ' … ', 12) AS excerpt
--   FROM note_fts
--   JOIN work_note n ON n.note_id = note_fts.rowid
--   WHERE note_fts MATCH 'unreliable narrator'
--   ORDER BY rank;

-- The library (works you own) vs. the wishlist (works with no copy):
--   SELECT w.title FROM work w
--   WHERE EXISTS (SELECT 1 FROM copy c WHERE c.work_id = w.work_id);
--   SELECT w.title FROM work w
--   WHERE NOT EXISTS (SELECT 1 FROM copy c WHERE c.work_id = w.work_id);

-- All unread sci-fi with their author(s) — plain relational, no FTS:
--   SELECT w.title, a.sort_name
--   FROM work w
--   JOIN work_genre  wg ON wg.work_id = w.work_id
--   JOIN genre       g  ON g.genre_id = wg.genre_id
--   JOIN work_author wa ON wa.work_id = w.work_id
--   JOIN author      a  ON a.author_id = wa.author_id
--   WHERE g.name = 'Science Fiction' AND w.read_status = 'unread';

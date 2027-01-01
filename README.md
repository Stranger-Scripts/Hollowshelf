# Hollowshelf

A personal book library — a native desktop app built with [NiceGUI](https://nicegui.io).

Browse and full-text-search your collection, add books by looking them up on
Open Library / Google Books (or by hand), write markdown reviews and a dated
reading journal. Data lives in a local SQLite database (FTS5 schema, shipped
inside the package) in your OS user-data directory.

## Requirements

- **Python:** `>= 3.12` (Tested up to `3.14`)
- **Platform-specific backends:** Automatically handled via `pyproject.toml` (`pywebview` native on Windows/macOS, `PyQt6` WebEngine on Linux).

## Run it

This project uses `uv` for fast, reproducible dependency management.

```bash
# 1. Pin the Python version and sync dependencies into a virtual environment
uv python pin 3.13
uv sync

# 2. Launch the native window application
uv run hollowshelf
```

On first launch you'll be asked for your name and email. These are stored
locally and used only to build the `User-Agent` the free book APIs ask for
(Open Library requests that apps identify themselves). You can change them later
under **Settings**.

## Where your data lives

The library is stored outside the source tree, so it survives re-clones and
`git clean` (DATA-001):

| What | Linux (XDG) | Windows |
|------|-------------|---------|
| `library.db`, `backups/`, `covers/`, UI storage | `~/.local/share/hollowshelf/` | `%LOCALAPPDATA%\hollowshelf\` |
| `book_cache.db` (disposable) | `~/.cache/hollowshelf/` | `%LOCALAPPDATA%\hollowshelf\Cache\` |

Override the data directory with `HOLLOWSHELF_DATA_DIR` or
`uv run hollowshelf --data-dir PATH` (the cache then moves under it too).
If a library from an older version exists at `<repo>/data/library.db`, the
first start offers a one-time import; the original file is left untouched.

### Covers

Cover images are stored in `covers/`, so they show without a network connection.
Missing ones are downloaded in the background on the next start. That includes
books added before this feature existed.

### Backups

Every start saves a copy of the library to `backups/` in the data directory and
keeps the newest 10. If a backup fails, the app still starts, tells you, and
leaves the older backups alone. When a new version of Hollowshelf has to upgrade
the library, it first saves a copy next to it (such as `library.db.v0.bak`),
which is never cleaned up automatically. If the upgrade fails, it is undone and
the app says why. **Settings → Back up now** saves a copy to any
path you choose. Each backup is a complete `library.db`, including your email
and API key. Cover images aren't included: after a restore they are downloaded
again from their saved addresses.

## Layout

```
run.py                     # convenience launcher
src/hollowshelf/
  collection_schema.sql    # the SQLite + FTS5 schema (version 1, frozen)
  cli.py                   # entry point: --data-dir, storage env, then the app
  app.py                   # builds the DB, registers pages, runs the native window
  config.py                # paths (platformdirs) and constants
  backup.py                # automatic startup backups + "Back up now"
  covers.py                # local copies of cover images
  migrations.py            # schema versions: creates and upgrades the library
  db.py                    # settings, book/note CRUD, FTS search
  validation.py            # checks for ISBNs and dates typed in the form
  book_client.py           # Open Library / Google Books lookup client
  state.py                 # shared DB handle + lazily-built API client
  ui/
    common.py              # header/nav, option maps, first-run prompt
    browse.py              # library grid + search/filter
    book_form.py           # add/edit form, API lookup, markdown editors, journal
    startup_error.py       # shown when the library can't be opened
    settings.py            # name/email, API key, backups, storage info
```

## Notes

- The book APIs are free and need no key. Lookups are cached in `book_cache.db`
  (see the table above) for 30 days ("not found" for one day), and run off the UI
  thread (`run.io_bound`) so the window never freezes. All sources are asked at
  the same time, and results appear as each one answers.
- Audiobook/format detection from the APIs is only a hint — correct it in the form.
- `native=True` uses `pywebview`; on Linux it needs a webview backend
  (e.g. `python3-gi gir1.2-webkit2-4.1`, or install `pywebview[qt]`).

## Roadmap

What's planned, in what order, and the rules for getting it in — all under [`docs/`](docs/):

- [URS.md](docs/URS.md) — the requirements: IDs, priorities, acceptance criteria, status
- [ROADMAP.md](docs/ROADMAP.md) — which milestone each requirement lands in, plus the Parking Lot
- [GUIDELINES.md](docs/GUIDELINES.md) — scope gate, Definition of Done, branching and commits
- [DECISIONS.md](docs/DECISIONS.md) — the decision log

The ideas previously listed here are now tracked as requirements, or parked in the
[Parking Lot](docs/ROADMAP.md#parking-lot-not-scheduled).

## License

[MIT](LICENSE) · © 2026 Gabriel Geissler

On Linux the app runs on PyQt6 (GPL-3.0) via pywebview, so a bundled Linux
binary is distributed under GPL-3.0 terms as a whole; installs from source are
unaffected. Third-party notices land with the About page (LIC-003).

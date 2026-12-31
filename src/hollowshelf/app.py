"""Application wiring: build the database, register pages, run a native window."""

from __future__ import annotations

import multiprocessing
import sqlite3

from nicegui import app, ui

from . import backup, config, state
from .db import OPEN_ERRORS, Database
from .ui import book_form, browse, common, settings, startup_error


def _register_pages() -> None:
    config.covers_dir().mkdir(parents=True, exist_ok=True)
    app.add_static_files(common.COVERS_ROUTE, config.covers_dir())

    @ui.page("/")
    def _index() -> None:
        browse.render()

    @ui.page("/book/new")
    def _new_book() -> None:
        book_form.render(None)

    @ui.page("/book/{book_id}")
    def _edit_book(book_id: int) -> None:
        book_form.render(book_id)

    @ui.page("/settings")
    def _settings() -> None:
        settings.render()


def _register_error_page(error: Exception) -> None:
    @ui.page("/")
    def _error() -> None:
        startup_error.render(error)


def _startup_backup() -> None:
    """Back up the library before it is opened, so before any conversion runs.

    A failure must not lock the user out of their library: it is kept in
    ``state`` for the UI to report.
    """
    try:
        backup.backup_on_startup(config.db_path(), config.backup_dir())
    except (backup.BackupError, sqlite3.Error, OSError) as error:
        state.startup_backup_error = str(error)


def main() -> None:
    # The native window's subprocess may re-run main() (run.py, python -m). It
    # only shows the window, so it must not back up or upgrade the library too.
    if multiprocessing.current_process().name != "MainProcess":
        return
    _startup_backup()
    # The legacy-import offer (DATA-001) only makes sense on a first start:
    # the check has to run before Database() creates the new file.
    if not config.db_path().exists():
        state.pending_legacy_import = config.legacy_db_path()
    try:
        state.db = Database(config.db_path(), config.schema_sql())
    except OPEN_ERRORS as error:
        _register_error_page(error)
    else:
        # Late-bound on purpose: the legacy import (browse.py) swaps state.db.
        app.on_shutdown(lambda: state.db.close())
        _register_pages()
        app.on_startup(common.store_missing_covers)
    ui.run(
        native=True,
        reload=False,
        title=config.APP_NAME,
        port=8003,
        storage_secret="hollowshelf-local",
    )


if __name__ in {"__main__", "__mp_main__"}:
    main()

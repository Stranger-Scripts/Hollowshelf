"""Settings: edit the name/email used for the API User-Agent."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import platformdirs
import webview
from nicegui import app, run, ui

from .. import backup, config, state
from ..i18n import _, ngettext
from . import common


def _backup_problem(code: str) -> str:
    return {
        "not_absolute": _("Enter the full path, starting from the drive or root."),
        "is_library": _("That is the library itself. Choose another file."),
        "no_folder": _("That folder doesn't exist."),
        "is_folder": _("That is a folder. Add a file name."),
        "exists": _("That file already exists. Choose another name."),
        "damaged": _("The library file looks damaged, so no backup was written."),
    }.get(code, code)


def _suggested_backup_path() -> str:
    folder = platformdirs.user_documents_path()
    if not folder.is_dir():
        folder = Path.home()
    return str(folder / f"hollowshelf-{datetime.now():%Y-%m-%d-%H%M%S}.db")


def _backup_card() -> None:
    with ui.card().classes("w-full gap-3"):
        ui.label(_("Backups")).classes("text-lg font-semibold")
        ui.label(
            ngettext(
                "Hollowshelf backs up your library every time it starts and keeps "
                "the newest %d backup.",
                "Hollowshelf backs up your library every time it starts and keeps "
                "the newest %d backups.",
                backup.KEEP,
            )
            % backup.KEEP
        ).classes("text-sm opacity-80")
        if state.startup_backup_error is not None:
            ui.label(
                _("The last automatic backup failed: {error}").format(
                    error=_backup_problem(state.startup_backup_error)
                )
            ).classes("text-sm text-negative")
        ui.label(
            _(
                "You can also save a copy anywhere you like, such as a USB drive. "
                "It contains everything, including your email and API key."
            )
        ).classes("text-sm opacity-80")

        path = ui.input(_("Save backup as"), value=_suggested_backup_path()).classes(
            "w-full"
        )
        # The system dialog already asked about replacing the file it returned.
        confirmed: set[str] = set()

        async def browse() -> None:
            window = app.native.main_window
            if window is None:
                return
            current = Path(path.value or _suggested_backup_path())
            chosen = await window.create_file_dialog(
                webview.FileDialog.SAVE,
                directory=str(current.parent),
                save_filename=current.name,
            )
            if chosen:
                # Depending on the platform: a path, or a tuple with one path.
                path.value = chosen if isinstance(chosen, str) else chosen[0]
                confirmed.add(path.value)

        async def back_up() -> None:
            text = (path.value or "").strip()
            dest = Path(text).expanduser()
            button.disable()
            try:
                await run.io_bound(
                    backup.backup_to, config.db_path(), dest, text in confirmed
                )
            except backup.BackupError as error:
                ui.notify(_backup_problem(error.code), type="warning")
            except (sqlite3.Error, OSError) as error:
                ui.notify(
                    _("Backup failed: {error}").format(error=error), type="negative"
                )
            else:
                confirmed.discard(text)
                ui.notify(
                    _("Backup saved to {path}").format(path=dest), type="positive"
                )
                path.value = _suggested_backup_path()
            finally:
                button.enable()

        with ui.row().classes("w-full justify-end"):
            ui.button(_("Browse…"), icon="folder_open", on_click=browse).props("flat")
            button = ui.button(_("Back up now"), icon="save_alt", on_click=back_up)


def render() -> None:
    common.header("settings")
    profile = state.db.get_profile()

    with ui.column().classes("w-full max-w-screen-md mx-auto p-4 gap-4"):
        ui.label(_("Settings")).classes("text-2xl font-bold")

        with ui.card().classes("w-full gap-3"):
            ui.label(_("Identity")).classes("text-lg font-semibold")
            ui.label(
                _(
                    "Sent as the User-Agent when looking up books, so the free APIs "
                    "can identify the app (Open Library asks for this). Stored locally "
                    "in your library database — never shared anywhere else."
                )
            ).classes("text-sm opacity-80")
            name = ui.input(_("Name"), value=profile["name"]).classes("w-full")
            email = ui.input(_("Email"), value=profile["email"]).classes("w-full")

            preview = ui.label().classes("text-xs font-mono opacity-70")

            def update_preview() -> None:
                ua = f"{config.APP_NAME}/{config.APP_VERSION}"
                if email.value.strip():
                    ua += f" (contact: {email.value.strip()})"
                preview.text = _("User-Agent: {ua}").format(ua=ua)

            email.on("update:model-value", lambda: update_preview())
            update_preview()

            def save() -> None:
                if not name.value.strip() or not email.value.strip():
                    ui.notify(_("Both fields are required"), type="warning")
                    return
                if "@" not in email.value:
                    ui.notify(_("That doesn't look like an email"), type="warning")
                    return
                state.db.set_profile(name.value, email.value)
                ui.notify(_("Saved"), type="positive")

            with ui.row().classes("w-full justify-end"):
                ui.button(_("Save"), icon="save", on_click=save)

        with ui.card().classes("w-full gap-3"):
            ui.label(_("Google Books")).classes("text-lg font-semibold")
            ui.label(
                _(
                    "Optional. Without a key, Google Books shares a small daily quota "
                    "that runs out (lookups then quietly return nothing). Add your own "
                    "free key — enable the Books API in the Google Cloud console — to "
                    "raise it. Stored locally in your library database."
                )
            ).classes("text-sm opacity-80")
            api_key = ui.input(
                _("API key"),
                value=state.db.get_setting("google_books_api_key", "") or "",
                password=True,
                password_toggle_button=True,
            ).classes("w-full")

            def save_key() -> None:
                state.db.set_setting(
                    "google_books_api_key", (api_key.value or "").strip()
                )
                ui.notify(_("Saved"), type="positive")

            with ui.row().classes("w-full justify-end"):
                ui.button(_("Save"), icon="save", on_click=save_key)

        _backup_card()

        with ui.card().classes("w-full gap-1"):
            ui.label(_("Storage")).classes("text-lg font-semibold")
            ui.label(
                _("Library database: {path}").format(path=config.db_path())
            ).classes("text-xs font-mono opacity-70")
            ui.label(
                _("Automatic backups: {path}").format(path=config.backup_dir())
            ).classes("text-xs font-mono opacity-70")
            ui.label(_("API cache: {path}").format(path=config.cache_path())).classes(
                "text-xs font-mono opacity-70"
            )

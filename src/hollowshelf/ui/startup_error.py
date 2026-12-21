"""The only page there is when the library could not be opened (DATA-002)."""

from __future__ import annotations

from nicegui import ui

from .. import config
from ..backup import BackupError
from ..i18n import _
from ..migrations import LibraryTooNewError, MigrationError
from . import common


def _explain(error: Exception) -> str:
    if isinstance(error, LibraryTooNewError):
        return _(
            "It was last used with a newer version of Hollowshelf. Update "
            "Hollowshelf to open it. Your library hasn't been changed."
        )
    if isinstance(error, MigrationError):
        return _(
            "Upgrading it for this version of Hollowshelf failed. The upgrade was "
            "undone, so your library is as it was before."
        )
    if isinstance(error, BackupError):
        return _(
            "It needs an upgrade, but the backup that has to come first failed. "
            "Your library hasn't been changed."
        )
    return _(
        "The file may be damaged or not accessible. If you need an earlier copy, "
        "look in the backup folder below."
    )


def render(error: Exception) -> None:
    reason = (
        common.backup_problem(error.code)
        if isinstance(error, BackupError)
        else str(error)
    )
    with (
        ui.column().classes("w-full max-w-screen-md mx-auto p-4"),
        ui.card().classes("w-full gap-3"),
    ):
        ui.label(_("Your library couldn't be opened")).classes("text-2xl font-bold")
        ui.label(_explain(error))
        with ui.column().classes("gap-1 text-xs font-mono opacity-70 break-all"):
            ui.label(_("Details: {error}").format(error=reason))
            ui.label(_("Library database: {path}").format(path=config.db_path()))
            ui.label(_("Automatic backups: {path}").format(path=config.backup_dir()))

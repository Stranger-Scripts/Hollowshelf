"""Add / edit a book: API lookup, the full form, markdown editors, journal."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterator
from datetime import UTC, datetime, tzinfo
from typing import Optional

from nicegui import run, ui

from .. import config, covers, state
from ..book_client import BookClient, BookResult, FailureReason, OnFailure
from ..i18n import _
from ..validation import is_date, is_isbn
from . import common

_DATES = ("publication_date", "acquired_date")
_CHECKED = ("isbn13", *_DATES)
_MEDIA_TO_FORMAT = {"print": "physical", "ebook": "ebook", "audiobook": "audiobook"}


def render(book_id: Optional[int]) -> None:
    common.header("add" if book_id is None else "library")
    if not common.ensure_profile():
        return

    book = state.db.get_book(book_id) if book_id is not None else None
    if book_id is not None and book is None:
        with ui.column().classes("w-full max-w-screen-md mx-auto p-6 gap-3"):
            ui.label(_("That book no longer exists.")).classes("text-lg")
            ui.button(_("Back to library"), on_click=lambda: ui.navigate.to("/"))
        return

    f: dict[str, object] = {}

    with ui.column().classes("w-full max-w-screen-lg mx-auto p-4 gap-4"):
        ui.label(
            _("Add a book")
            if book is None
            else _("Edit · {title}").format(title=book["title"])
        ).classes("text-2xl font-bold")

        if book is None:
            _lookup_card(f)
        store_cover = _form_card(f, book)
        _action_row(f, book_id, store_cover)
        if book is not None:
            # Also covers a book that was just added: saving it leads here.
            ui.timer(0, store_cover, once=True)
            _journal_card(book_id)


# --------------------------------------------------------------------------- #
#  Metadata lookup (Open Library / Google Books)
# --------------------------------------------------------------------------- #


def _lookup_card(f: dict) -> None:
    with ui.expansion(
        _("Look up metadata (Open Library / Google Books)"), icon="search", value=True
    ).classes("w-full border rounded"):
        with ui.column().classes("w-full p-2 gap-3"):
            with ui.row().classes("w-full items-end gap-2"):
                isbn = ui.input("ISBN", placeholder="978…").classes("grow")
                isbn_btn = ui.button(_("Search ISBN"), icon="search")
            with ui.row().classes("w-full items-end gap-2"):
                title = ui.input(_("Title")).classes("grow")
                author = ui.input(_("Author")).classes("w-48")
                lang = ui.select(
                    {None: _("Any"), "en": _("English"), "de": _("German")},
                    value=None,
                    label=_("Language"),
                ).classes("w-32")
                title_btn = ui.button(_("Search title"), icon="search")

            spinner = ui.spinner(size="lg")
            spinner.visible = False
            results = ui.column().classes("w-full gap-2")

            latest = 0  # number of the newest lookup; older ones stop updating

            def show(items: list[BookResult]) -> None:
                results.clear()
                with results:
                    for res in items:
                        _result_card(res, f)

            async def run_lookup(
                start: Callable[[BookClient, OnFailure], Iterator[list[BookResult]]],
            ) -> None:
                """Show the results so far each time a source answers."""
                nonlocal latest
                failures: list[tuple[str, FailureReason]] = []
                client = state.get_client()
                updates = start(
                    client, lambda source, why: failures.append((source.label, why))
                )

                def step() -> list[BookResult] | None:
                    return next(updates, None)

                latest += 1
                current = latest
                results.clear()
                spinner.visible = True
                shown: list[BookResult] = []
                # Each step blocks until the next source answers; None = finished.
                while (items := await run.io_bound(step)) is not None:
                    if current != latest or results.is_deleted:
                        return
                    if items != shown:
                        show(items)
                        shown = items
                if current != latest or results.is_deleted:
                    return
                spinner.visible = False
                with results:
                    for source, reason in failures:
                        with ui.row().classes("items-center gap-2 no-wrap"):
                            ui.icon("warning", color="warning")
                            ui.label(_failure_text(source, reason)).classes("text-sm")
                    if not shown and len(failures) < len(client.providers):
                        ui.label(_no_match_text(bool(failures))).classes(
                            "text-sm opacity-70"
                        )

            async def do_isbn() -> None:
                if not isbn.value.strip():
                    return
                number = isbn.value.strip()
                await run_lookup(lambda c, failed: c.iter_isbn(number, failed))

            async def do_title() -> None:
                if not title.value.strip():
                    return
                query = (title.value.strip(), author.value.strip() or None, lang.value)
                await run_lookup(lambda c, failed: c.iter_title(*query, 8, failed))

            isbn_btn.on_click(do_isbn)
            isbn.on("keydown.enter", do_isbn)
            title_btn.on_click(do_title)
            title.on("keydown.enter", do_title)


def _failure_text(source: str, reason: FailureReason) -> str:
    """Tell the user which source gave no answer, and what to do about it."""
    if reason is FailureReason.UNREACHABLE:
        text = _("{source} couldn't be reached. Check your internet connection.")
    elif reason is FailureReason.TIMEOUT:
        text = _("{source} took too long to answer. Try again in a moment.")
    elif reason is FailureReason.RATE_LIMITED:
        text = _("{source} has reached its request limit. Try again later.")
    else:
        text = _("{source} had a problem and gave no answer. Try again later.")
    return text.format(source=source)


def _no_match_text(some_failed: bool) -> str:
    if some_failed:
        return _("No matches from the sources that answered.")
    return _("No matches.")


def _result_card(res: BookResult, f: dict) -> None:
    with ui.card().classes("w-full"):
        with ui.row().classes("items-start gap-3 no-wrap"):
            if thumbnail := res.thumbnail_url or res.cover_url:
                ui.image(thumbnail).classes("w-16 h-24 object-cover rounded")
            with ui.column().classes("grow gap-0"):
                ui.label(res.title).classes("font-semibold")
                if res.authors:
                    ui.label(", ".join(res.authors)).classes("text-sm")
                media = res.media if res.media != "unknown" else None
                meta = " · ".join(str(x) for x in (res.year, media, res.source) if x)
                ui.label(meta).classes("text-xs opacity-70")
            ui.button(
                _("Use"), icon="check", on_click=lambda r=res: _apply(r, f)
            ).props("outline")


def _apply(res: BookResult, f: dict) -> None:
    f["title"].value = res.title or ""
    f["authors"].value = "\n".join(res.authors)
    f["isbn13"].value = res.isbn_13 or res.isbn_10 or ""
    f["publication_date"].value = str(res.year) if res.year else ""
    f["publisher"].value = res.publisher or ""
    f["language"].value = res.language or ""
    f["cover_image_url"].value = res.cover_url or ""
    f["description"].value = res.description or ""
    f["page_count"].value = res.page_count
    if res.media in _MEDIA_TO_FORMAT:
        f["format"].value = _MEDIA_TO_FORMAT[res.media]
    for key in _CHECKED:
        f[key].validate()
    ui.notify(_("Filled from “{title}”").format(title=res.title))


# --------------------------------------------------------------------------- #
#  The form
# --------------------------------------------------------------------------- #


def _form_card(f: dict, book: Optional[dict]) -> Callable[[], Awaitable[None]]:
    """Build the form. Returns the function that stores the saved cover locally."""
    b = book or {}
    with ui.card().classes("w-full gap-3"):
        with ui.row().classes("w-full gap-3 no-wrap"):
            with ui.column().classes("grow gap-3"):
                f["title"] = ui.input(_("Title"), value=b.get("title", "")).classes(
                    "w-full"
                )
                f["subtitle"] = ui.input(
                    _("Subtitle"), value=b.get("subtitle") or ""
                ).classes("w-full")
                f["authors"] = ui.textarea(
                    _("Authors (one per line)"),
                    value="\n".join(b.get("authors", [])),
                ).classes("w-full")
                f["narrators"] = ui.textarea(
                    _("Narrators (one per line, optional)"),
                    value="\n".join(b.get("narrators", [])),
                ).classes("w-full")
                f["genres"] = ui.input(
                    _("Genres (comma-separated)"),
                    value=", ".join(b.get("genres", [])),
                ).classes("w-full")
            # Cover preview (bound to the URL field once it exists, below).
            with ui.column().classes("items-center gap-1 w-32"):
                ui.label(_("Cover")).classes("text-xs opacity-60")
                cover = ui.image().classes("w-32 h-48 object-cover rounded border")
                cover_problem = ui.label(
                    _("Not saved locally. Hollowshelf tries again on every start.")
                ).classes("text-xs text-negative")
                cover_problem.visible = False

        with ui.row().classes("w-full gap-3 flex-wrap"):
            f["format"] = ui.select(
                common.formats(),
                value=b.get("format", "physical"),
                label=_("Format"),
            ).classes("w-40")
            f["read_status"] = ui.select(
                common.read_statuses(),
                value=b.get("read_status", "unread"),
                label=_("Status"),
            ).classes("w-40")
            f["rating"] = ui.select(
                common.RATINGS,
                value=b.get("rating") or 0,
                label=_("Rating"),
            ).classes("w-32")
            f["language"] = (
                ui.input(
                    _("Language code"),
                    value=b.get("language") or "",
                )
                .props("placeholder=en, de…")
                .classes("w-32")
            )

        with ui.row().classes("w-full gap-3 flex-wrap"):
            f["isbn13"] = ui.input(
                "ISBN-13", value=b.get("isbn13") or "", validation=_isbn_problem
            ).classes("w-48")
            f["publisher"] = ui.input(
                _("Publisher"), value=b.get("publisher") or ""
            ).classes("w-56")
            f["publication_date"] = ui.input(
                _("Published"),
                value=b.get("publication_date") or "",
                placeholder=_("YYYY"),
                validation=_date_problem,
            ).classes("w-40")
            f["acquired_date"] = ui.input(
                _("Acquired"),
                value=b.get("acquired_date") or "",
                placeholder=_("YYYY-MM-DD"),
                validation=_date_problem,
            ).classes("w-40")
            for key in _CHECKED:
                # On leaving the field: half-typed input isn't wrong yet.
                f[key].without_auto_validation()
                f[key].on("blur", f[key].validate)
                f[key].validate()  # a wrong ISBN can have been saved before

        with ui.row().classes("w-full gap-3 flex-wrap"):
            f["page_count"] = ui.number(
                _("Pages"),
                value=b.get("page_count"),
                format="%d",
            ).classes("w-32")
            f["duration_minutes"] = ui.number(
                _("Duration (min)"),
                value=b.get("duration_minutes"),
                format="%d",
            ).classes("w-40")
            f["file_format"] = (
                ui.input(
                    _("File format"),
                    value=b.get("file_format") or "",
                )
                .props("placeholder=EPUB, MP3…")
                .classes("w-40")
            )
            f["series"] = ui.input(_("Series"), value=b.get("series") or "").classes(
                "w-56"
            )
            f["series_position"] = ui.number(
                _("Series #"),
                value=b.get("series_position"),
                format="%g",
            ).classes("w-28")

        with ui.row().classes("w-full gap-3 flex-wrap"):
            f["location"] = ui.input(
                _("Location"),
                value=b.get("location") or "",
                placeholder=_("Shelf B3, Kindle, Audible…"),
            ).classes("grow")
            f["cover_image_url"] = ui.input(
                _("Cover image URL"),
                value=b.get("cover_image_url") or "",
            ).classes("grow")

        # Wire the cover preview to the URL field.
        cover_url = f["cover_image_url"]
        cover.bind_source_from(cover_url, "value", common.cover_source)
        cover_url.on_value_change(lambda: cover_problem.set_visibility(False))

        f["description"] = _markdown_field(_("Description"), b.get("description") or "")
        f["review"] = _markdown_field(_("Review"), b.get("review") or "")

    async def store_cover() -> None:
        url = cover_url.value or ""
        if not covers.is_remote(url):
            return
        stored = await run.io_bound(covers.store, url, config.covers_dir())
        # The page may be gone by now, or show another cover.
        if cover.is_deleted or cover_url.value != url:
            return
        cover.set_source(common.cover_source(url))
        cover_problem.visible = not stored

    return store_cover


def _isbn_problem(value: Optional[str]) -> Optional[str]:
    """Only a hint: some books were printed with a wrong ISBN."""
    text = (value or "").strip()
    return None if not text or is_isbn(text) else _("Not a valid ISBN")


def _date_problem(value: Optional[str]) -> Optional[str]:
    text = (value or "").strip()
    return None if not text or is_date(text) else _("Not a valid date")


def _markdown_field(label: str, value: str):
    ui.label(label).classes("text-sm font-medium mt-2")
    with ui.row().classes("w-full gap-3 no-wrap items-stretch"):
        editor = (
            ui.codemirror(
                value=value,
                language="markdown",
                line_wrapping=True,
            )
            .classes("w-1/2 border rounded")
            .style("height: 16rem")
        )
        with (
            ui.scroll_area().classes("w-1/2 border rounded p-2").style("height: 16rem")
        ):
            preview = ui.markdown(value)
        preview.bind_content_from(editor, "value")
    return editor


# --------------------------------------------------------------------------- #
#  Save / delete
# --------------------------------------------------------------------------- #


def _collect(f: dict) -> dict:
    def lines(key: str) -> list[str]:
        return [s.strip() for s in (f[key].value or "").splitlines() if s.strip()]

    rating = f["rating"].value
    return {
        "title": f["title"].value,
        "subtitle": f["subtitle"].value,
        "authors": lines("authors"),
        "narrators": lines("narrators"),
        "genres": [
            g.strip() for g in (f["genres"].value or "").split(",") if g.strip()
        ],
        "format": f["format"].value,
        "read_status": f["read_status"].value,
        "rating": rating or None,
        "language": f["language"].value,
        "isbn13": f["isbn13"].value,
        "publisher": f["publisher"].value,
        "publication_date": f["publication_date"].value,
        "acquired_date": f["acquired_date"].value,
        "page_count": f["page_count"].value,
        "duration_minutes": f["duration_minutes"].value,
        "file_format": f["file_format"].value,
        "series": f["series"].value,
        "series_position": f["series_position"].value,
        "location": f["location"].value,
        "cover_image_url": f["cover_image_url"].value,
        "description": f["description"].value,
        "review": f["review"].value,
    }


def _action_row(
    f: dict, book_id: Optional[int], store_cover: Callable[[], Awaitable[None]]
) -> None:
    with ui.row().classes("w-full justify-between"):
        ui.button(_("Cancel"), on_click=lambda: ui.navigate.to("/")).props("flat")
        with ui.row().classes("gap-2"):
            if book_id is not None:
                ui.button(
                    _("Delete"),
                    icon="delete",
                    color="negative",
                    on_click=lambda: _confirm_delete(book_id),
                ).props("outline")
            ui.button(
                _("Save"),
                icon="save",
                on_click=lambda: _save(f, book_id, store_cover),
            )


async def _save(
    f: dict, book_id: Optional[int], store_cover: Callable[[], Awaitable[None]]
) -> None:
    data = _collect(f)
    if not (data["title"] or "").strip():
        ui.notify(_("Title is required"), type="warning")
        return
    if not all([f[key].validate() for key in _DATES]):
        ui.notify(_("Check the dates: use YYYY, YYYY-MM or YYYY-MM-DD"), type="warning")
        return
    if not f["isbn13"].validate():
        ui.notify(_("The ISBN may have a typo. Please check it."), type="warning")
    if book_id is None:
        new_id = state.db.create_book(data)
        ui.notify(_("Book added"), type="positive")
        ui.navigate.to(f"/book/{new_id}")
    else:
        before = state.db.get_book(book_id)
        state.db.update_book(book_id, data)
        ui.notify(_("Saved"), type="positive")
        if before:
            common.discard_cover(before["cover_image_url"])
        await store_cover()


def _confirm_delete(book_id: int) -> None:
    with ui.dialog() as dialog, ui.card().classes("gap-3"):
        ui.label(_("Delete this book and all its notes?"))
        with ui.row().classes("w-full justify-end gap-2"):
            ui.button(_("Cancel"), on_click=dialog.close).props("flat")

            def do() -> None:
                book = state.db.get_book(book_id)
                state.db.delete_book(book_id)
                if book:
                    common.discard_cover(book["cover_image_url"])
                dialog.close()
                ui.notify(_("Deleted"))
                ui.navigate.to("/")

            ui.button(_("Delete"), color="negative", on_click=do)
    dialog.open()


# --------------------------------------------------------------------------- #
#  Reading journal (work_note)
# --------------------------------------------------------------------------- #


def _journal_card(book_id: int) -> None:
    with ui.card().classes("w-full gap-3"):
        ui.label(_("Reading journal")).classes("text-lg font-semibold")
        notes_box = ui.column().classes("w-full gap-2")

        def refresh() -> None:
            notes_box.clear()
            notes = state.db.list_notes(book_id)
            labels = common.entry_types()
            with notes_box:
                if not notes:
                    ui.label(_("No notes yet.")).classes("text-sm opacity-70")
                for n in notes:
                    with ui.card().classes("w-full bg-gray-50 dark:bg-gray-800"):
                        with ui.row().classes("w-full justify-between items-center"):
                            ui.label(
                                f"{labels.get(n['entry_type'], n['entry_type'])}"
                                f" · {_entry_date(n['note_date'])}"
                            ).classes("text-xs opacity-70")
                            ui.button(
                                icon="delete",
                                color="negative",
                                on_click=lambda nid=n["note_id"]: _del_note(
                                    nid, refresh
                                ),
                            ).props("flat dense round")
                        ui.markdown(n["content"])

        with ui.row().classes("w-full items-end gap-2"):
            entry_type = ui.select(
                common.entry_types(),
                value="note",
                label=_("Type"),
            ).classes("w-40")
        editor = (
            ui.codemirror(
                language="markdown",
                line_wrapping=True,
            )
            .classes("w-full border rounded")
            .style("height: 10rem")
        )

        def add() -> None:
            content = (editor.value or "").strip()
            if not content:
                ui.notify(_("Write something first"), type="warning")
                return
            state.db.add_note(book_id, entry_type.value, content)
            editor.value = ""
            refresh()
            ui.notify(_("Note added"), type="positive")

        ui.button(_("Add note"), icon="add", on_click=add)
        refresh()


def _entry_date(stored: str, tz: Optional[tzinfo] = None) -> str:
    """The database stores UTC; show the time on the user's clock."""
    try:
        date = datetime.fromisoformat(stored).replace(tzinfo=UTC)
    except ValueError:
        return stored
    return date.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def _del_note(note_id: int, refresh) -> None:
    state.db.delete_note(note_id)
    refresh()

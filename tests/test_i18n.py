"""Translations are there and the toggle switches to them (UI-002)."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from babel.messages.pofile import read_po
from nicegui import ui
from nicegui.testing import User
from simulation import simulate

from hollowshelf import i18n
from hollowshelf.db import Database


def test_the_compiled_translations_are_up_to_date() -> None:
    """Also proves, in CI, that installing the app compiles them."""
    source = i18n.LOCALE_DIR / "de" / "LC_MESSAGES" / f"{i18n.DOMAIN}.po"
    with source.open("rb") as po:
        messages = [m for m in read_po(po) if m.id and m.string and not m.fuzzy]
    assert messages
    i18n._catalogs.clear()
    german = i18n._catalog("de")
    for message in messages:
        if isinstance(message.id, tuple):
            one, many = message.id
            translated = tuple(german.ngettext(one, many, n) for n in (1, 2))
        else:
            translated = german.gettext(str(message.id))
        assert translated == message.string, "run `uv sync` to compile them"


def test_the_toggle_switches_the_language(library: Database) -> None:
    async def scenario(user: User) -> None:
        await user.open("/settings")
        await user.should_see("Settings")
        for code, heading in (("de", "Einstellungen"), ("en", "Settings")):
            [toggle] = user.find(ui.toggle).elements
            toggle.value = code
            await user.open("/settings")
            await user.should_see(heading)

    simulate(scenario)


def test_missing_translations_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(i18n, "LOCALE_DIR", tmp_path)
    monkeypatch.setattr(i18n, "_catalogs", {})
    with caplog.at_level(logging.WARNING):
        assert i18n._catalog("en").gettext("Settings") == "Settings"
        assert not caplog.records  # English needs no catalog
        assert i18n._catalog("de").gettext("Settings") == "Settings"
    assert "uv sync" in caplog.text

"""Drive the real pages in NiceGUI's user simulation: no browser, no network.

Use it together with the ``library`` fixture, which sets up the app's library.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Awaitable, Callable

from nicegui import ui
from nicegui.testing import User, UserInteraction, user_simulation

from hollowshelf.app import _register_pages


def simulate(scenario: Callable[[User], Awaitable[None]]) -> None:
    async def main() -> None:
        async with user_simulation() as user:
            _register_pages()
            await scenario(user)

    # On its way out the simulation drops the modules that define pages.
    modules = dict(sys.modules)
    try:
        asyncio.run(main())
    finally:
        sys.modules.update(modules)


def on(user: User, element: ui.element) -> UserInteraction:
    """Interact with this very element."""
    return UserInteraction(user, {element}, None)


def newest[E: ui.element](elements: set[E]) -> E:
    """The one created last: in a dialog, or in the form below the lookup."""
    return max(elements, key=lambda element: element.id)


def field(user: User, label: str) -> ui.input:
    return newest(user.find(kind=ui.input, content=label).elements)


def lookup_field(user: User, label: str) -> ui.input:
    """The field in the lookup card, which comes before the form on the page."""
    fields = user.find(kind=ui.input, content=label).elements
    return min(fields, key=lambda element: element.id)


def grid(user: User) -> ui.aggrid:
    [element] = user.find(ui.aggrid).elements
    return element


def grid_titles(user: User) -> list[str]:
    return [row["title"] for row in grid(user).options["rowData"]]

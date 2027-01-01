"""Compiles the translations whenever the package is built or installed.

Everything else is configured in pyproject.toml. The app reads ``.mo`` files,
which aren't in Git; without them it would silently stay in English (UI-002).
"""

from pathlib import Path

from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po

# setuptools is only there while the package is being built.
from setuptools import setup  # type: ignore[import-not-found]
from setuptools.command.build_py import build_py  # type: ignore[import-not-found]


class BuildWithTranslations(build_py):
    def run(self) -> None:
        for source in Path("src/hollowshelf/locales").glob("*/LC_MESSAGES/*.po"):
            with source.open("rb") as po:
                catalog = read_po(po)
            with source.with_suffix(".mo").open("wb") as mo:
                write_mo(mo, catalog)
        super().run()


setup(cmdclass={"build_py": BuildWithTranslations})

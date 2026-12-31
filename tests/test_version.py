"""The version is defined once, in pyproject.toml (UPD-002)."""

from __future__ import annotations

import importlib
import importlib.metadata
import tomllib
from contextlib import closing
from pathlib import Path

import hollowshelf
from hollowshelf import config
from hollowshelf.book_client import BookClient

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def test_the_app_reports_the_version_from_pyproject():
    declared = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"][
        "version"
    ]
    assert hollowshelf.__version__ == declared, "run `uv sync` after a version change"
    assert config.APP_VERSION == declared


def test_lookups_identify_with_the_same_version(tmp_path):
    with closing(BookClient(cache_path=str(tmp_path / "c.db"))) as client:
        assert client.user_agent == f"Hollowshelf/{hollowshelf.__version__}"


def test_a_checkout_that_is_not_installed_still_starts(monkeypatch):
    def not_installed(name: str) -> str:
        raise importlib.metadata.PackageNotFoundError(name)

    with monkeypatch.context() as patch:
        patch.setattr(importlib.metadata, "version", not_installed)
        try:
            assert importlib.reload(hollowshelf).__version__ == "0+unknown"
        finally:
            patch.undo()
            importlib.reload(hollowshelf)
    assert hollowshelf.__version__ != "0+unknown"

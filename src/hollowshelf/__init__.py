"""Hollowshelf — a personal book library built with NiceGUI."""

from importlib.metadata import PackageNotFoundError, version

try:
    # Defined in pyproject.toml only; installing the package records it.
    __version__ = version("hollowshelf")
except PackageNotFoundError:  # run.py from a checkout that was never installed
    __version__ = "0+unknown"

"""Imports that only some commands need.

The plain install carries what reading a dump, reporting, and
converting need. Libraries that one command uses are optional extras,
imported when that command runs, so a missing one names the extra to
install instead of ending in a traceback.
"""

from importlib import import_module
from typing import Any


class MissingExtra(RuntimeError):
    """An optional library that this command needs is not installed."""


def need(module: str, library: str, extra: str) -> Any:
    """Import a module of an optional extra, or say how to install it."""
    try:
        return import_module(module)
    except ModuleNotFoundError as exc:
        # A library that is there but lacks something of its own is a
        # broken install, and its own message says more than ours.
        root = module.split(".")[0]
        if exc.name is None or exc.name.split(".")[0] != root:
            raise
        raise MissingExtra(
            f"this command needs {library}, which is not installed;"
            f' install it with: pip install "pgrecon[{extra}]"'
        ) from exc

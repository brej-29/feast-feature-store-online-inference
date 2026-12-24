"""Shared test helpers."""

import os
from pathlib import Path


def registry_location(path: Path) -> str:
    """Registry path in the form Feast can read on this OS.

    Feast treats a bare ``C:\\...`` path as URI scheme "c", so Windows needs the
    ``file://`` form. On Linux and macOS that same form is opened as a literal
    relative path called ``file:/...`` and fails.
    """
    return path.as_uri() if os.name == "nt" else str(path)

"""Make zipfile writable before a test builds a fixture ZIP.

`zipfile-inflate64`, somewhere in the import chain, replaces
`zipfile._get_compressor` with a signature CPython doesn't call it by.
`utils.zip_bounds` puts a compatible one back, so importing it is enough,
and fixtures are then read by the same `zipfile` the app runs with.
"""

import importlib


def reload_zipfile() -> None:
    """Have `zipfile` patched as it is in the app."""
    importlib.import_module("utils.zip_bounds")

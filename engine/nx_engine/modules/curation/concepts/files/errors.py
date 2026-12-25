from __future__ import annotations

from nx_engine.core.errors import InvalidError


class MapFileError(InvalidError):
    """A file that the app cannot use as a concept map."""

    code = "curation.map_file_not_usable"

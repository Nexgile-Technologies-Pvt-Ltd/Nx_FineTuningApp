"""Takes the file out of a form (RFC 7578), in memory only.

The window of the desktop app sends files as a form. The usual tools for forms write large files
into a temporary folder of the computer, where personal data would stay in plain text.
"""

from __future__ import annotations

import re
from urllib.parse import unquote

from nx_engine.modules.traces.imports.files import NotAnImportError

_BOUNDARY = re.compile(r'boundary=(?:"([^"]{1,70})"|([^\s;"]{1,70}))', re.IGNORECASE)
_ENCODED_NAME = re.compile(r";\s*filename\*=utf-8''([^\s;]+)", re.IGNORECASE)
_PLAIN_NAME = re.compile(r';\s*filename="([^"]*)"', re.IGNORECASE)


def in_form(content_type: str, body: bytes) -> tuple[str, bytes]:
    """The name and the content of the first file."""
    found = _BOUNDARY.search(content_type)
    if found is None:
        raise _incomplete()
    line = b"--" + (found.group(1) or found.group(2)).encode()
    if not body.startswith(line):
        raise _incomplete()
    start = 0
    while (end := body.find(b"\r\n" + line, start + len(line))) >= 0:
        head_end = body.find(b"\r\n\r\n", start, end)
        if head_end < 0:
            raise _incomplete()
        head = body[start:head_end].decode("utf-8", "replace")
        if (name := _file_name(head)) is not None:
            return name, body[head_end + 4 : end]
        start = end + 2
    raise _incomplete()


def _file_name(head: str) -> str | None:
    if (encoded := _ENCODED_NAME.search(head)) is not None:
        return unquote(encoded[1])
    if (plain := _PLAIN_NAME.search(head)) is not None:
        # Browsers write a quote and a line break in a name as %22, %0D and %0A.
        return re.sub("%(22|0D|0A)", lambda found: chr(int(found[1], 16)), plain[1])
    return None


def _incomplete() -> NotAnImportError:
    return NotAnImportError("The file arrived incomplete.", next_step="Choose it again.")

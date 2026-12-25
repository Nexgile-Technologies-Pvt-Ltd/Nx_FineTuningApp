"""What a connector tells the reader about a web page that it put together itself.

Confluence has parts that no reader can turn into text. The connector names them in the head of
the page, and the reader makes a note of each. The page can also come from somebody else, so a
note only takes a short name from it.
"""

from __future__ import annotations

import html
import re

_NAME = "nx-not-read"
_MARK = re.compile(rf'<meta name="{_NAME}" content="([^"<>]{{1,200}})">')
_STRANGE = re.compile(r"[^\w .:&()-]")


def not_read_mark(what: str) -> str:
    return f'<meta name="{_NAME}" content="{html.escape(what)}">'


def notes_in(page: str) -> list[str]:
    head = page.partition("</head>")[0]
    return [
        f"A part of this page was not read: {_STRANGE.sub('_', html.unescape(name))[:80]}."
        for name in _MARK.findall(head)
    ]

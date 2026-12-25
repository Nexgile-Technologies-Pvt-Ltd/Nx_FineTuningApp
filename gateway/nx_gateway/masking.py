"""No key in the log or in an error, wherever the words came from.

The gateway does not put a key there by itself. A library or a model server could: an error
about a header often repeats the header.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable

#: What the app hands out to agents, see `keys.py` of the router in the engine. The last four
#: characters stay, as on the router screen, so that the person can find the key.
_AGENT_KEY = re.compile(r"nx-[A-Za-z0-9_-]{39}([A-Za-z0-9_-]{4})")
_MASK = "•••"
#: Many model servers without a key ask for a word such as "none". That is no secret, and
#: without it an error would be hard to read.
_SHORTEST_SECRET = 8


class Masker:
    def __init__(self) -> None:
        self._secrets: tuple[str, ...] = ()

    def know(self, secrets: Iterable[str]) -> None:
        """The keys of the services behind the models."""
        long = {secret for secret in secrets if len(secret) >= _SHORTEST_SECRET}
        # A key also looks different inside JSON when it holds a quotation mark.
        long |= {json.dumps(secret)[1:-1] for secret in long}
        self._secrets = tuple(sorted(long, key=len, reverse=True))

    def text(self, text: str) -> str:
        for secret in self._secrets:
            text = text.replace(secret, _MASK)
        return _AGENT_KEY.sub(rf"nx-{_MASK}\1", text)

    def data(self, data: bytes) -> bytes:
        return self.text(data.decode()).encode()


class MaskingFormatter(logging.Formatter):
    def __init__(self, masker: Masker) -> None:
        super().__init__("%(asctime)s %(levelname)s %(name)s: %(message)s")
        self._masker = masker

    def format(self, record: logging.LogRecord) -> str:
        return self._masker.text(super().format(record))

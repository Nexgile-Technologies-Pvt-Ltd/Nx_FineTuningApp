"""IDs made from content, so that the same input always gives the same ID."""

from __future__ import annotations

import hashlib
import uuid


def content_id(*parts: str) -> str:
    """A UUID made from content: version 8 of RFC 9562, which Python 3.12 cannot set itself."""
    number = int.from_bytes(hashlib.sha256("\x1f".join(parts).encode()).digest()[:16])
    number = number & ~(0xF << 76) | 8 << 76
    number = number & ~(0b11 << 62) | 0b10 << 62
    return str(uuid.UUID(int=number))

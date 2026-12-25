"""Keys of agents. A key is shown once, and only its digest is kept."""

from __future__ import annotations

import hashlib
import re
import secrets
import unicodedata

PREFIX = "nx-"


def new_key() -> str:
    """256 random bits. That is too many to guess, so a plain digest is enough."""
    return PREFIX + secrets.token_urlsafe(32)


def digest_of(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def slug_of(name: str) -> str:
    """A name for the address: small letters, digits and hyphens."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:40].strip("-") or "agent"

"""The certificate with which the gateway of a team server encrypts its own port (NFR-11).

The folder holds `tls.crt` with the whole chain, and `tls.key`, as a secret of Kubernetes does. Certificates are renewed
every few weeks, so `look_again` takes a new one without a restart: new connections get it, and open ones go on. The
engine does the same for its port in `nx_engine/core/own_certificate.py`.
"""

from __future__ import annotations

import logging
import ssl
from pathlib import Path

logger = logging.getLogger(__name__)

CHAIN, KEY = "tls.crt", "tls.key"


class Certificate:
    """Keeps one TLS context up to date with the files."""

    def __init__(self, folder: Path) -> None:
        """Raise OSError or ssl.SSLError when the files are missing or do not fit together."""
        self._folder = folder
        self._loaded = self._read()
        self.context = self._with_files()

    def _read(self) -> tuple[bytes, ...]:
        return tuple((self._folder / name).read_bytes() for name in (CHAIN, KEY))

    def _with_files(self) -> ssl.SSLContext:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        # Without a password: OpenSSL would ask for one on the console, and wait there.
        context.load_cert_chain(self._folder / CHAIN, self._folder / KEY, "")
        return context

    def look_again(self) -> None:
        """Take a renewed certificate. When it cannot be used, the old one stays and the log says so."""
        try:
            found = self._read()
            if found == self._loaded:
                return
            self._with_files()  # In a context of its own first: a failure could leave half of it behind.
            self.context.load_cert_chain(self._folder / CHAIN, self._folder / KEY, "")
        except (OSError, ssl.SSLError) as error:
            logger.error(
                "The new certificate cannot be used, so the old one stays: %s", type(error).__name__
            )
            return
        self._loaded = found

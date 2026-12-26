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
    """Gives each new connection the certificate that is in the files now.

    The server keeps `context`. A renewed certificate comes in a context of its own, and each connection takes the
    newest one at its first message. Changing `context` itself would refuse whoever connects between the new
    certificate and the new key.
    """

    def __init__(self, folder: Path) -> None:
        """Raise OSError or ssl.SSLError when the files are missing or do not fit together."""
        self._folder = folder
        self._loaded = self._read()
        self._newest = self.context = self._with_files()
        self.context.sni_callback = self._take_newest

    def _read(self) -> tuple[bytes, ...]:
        return tuple((self._folder / name).read_bytes() for name in (CHAIN, KEY))

    def _with_files(self) -> ssl.SSLContext:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        # Without a password: OpenSSL would ask for one on the console, and wait there.
        context.load_cert_chain(self._folder / CHAIN, self._folder / KEY, "")
        return context

    def _take_newest(
        self, connection: ssl.SSLObject | ssl.SSLSocket, _name: str | None, _context: ssl.SSLContext
    ) -> None:
        connection.context = self._newest

    def look_again(self) -> None:
        """Take a renewed certificate. When it cannot be used, the old one stays and the log says so."""
        try:
            found = self._read()
            if found == self._loaded:
                return
            self._newest = self._with_files()
        except (OSError, ssl.SSLError) as error:
            logger.error(
                "The new certificate cannot be used, so the old one stays: %s", type(error).__name__
            )
            return
        self._loaded = found

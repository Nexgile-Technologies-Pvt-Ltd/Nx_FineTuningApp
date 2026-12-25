"""The certificate with which the team server encrypts its own port (NFR-11).

Without it, the ingress of the cluster ends the encryption, and the last step to the pod is open. The folder is a secret
of the type `kubernetes.io/tls`: `tls.crt` with the whole chain, and `tls.key`. Certificates are renewed every few weeks,
so this looks again each minute. New connections then get the new one, and open ones go on.
"""

from __future__ import annotations

import logging
import ssl
import threading
from pathlib import Path

log = logging.getLogger(__name__)

LOOK_EVERY = 60.0
"""Seconds. Kubernetes itself needs about a minute until a changed secret is in the pod."""
CHAIN, KEY = "tls.crt", "tls.key"


class OwnCertificate:
    """Keeps one TLS context up to date with the files."""

    def __init__(self, folder: Path) -> None:
        """Raise OSError or ssl.SSLError when the files are missing or do not fit together."""
        self._folder = folder
        self._loaded = self._read()
        self.context = self._with_files()
        self._stopped = threading.Event()

    def _read(self) -> tuple[bytes, ...]:
        return tuple((self._folder / name).read_bytes() for name in (CHAIN, KEY))

    def _with_files(self) -> ssl.SSLContext:
        # Asks no client for a certificate. Python allows TLS 1.2 and 1.3 here.
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        # Without a password: OpenSSL would ask for one on the console, and wait there.
        context.load_cert_chain(self._folder / CHAIN, self._folder / KEY, "")
        return context

    def look_again(self) -> bool:
        """Take a renewed certificate. When it cannot be used, the old one stays and the log says so."""
        try:
            found = self._read()
            if found == self._loaded:
                return False
            self._with_files()  # In a context of its own first, because a failure could leave half of it behind.
            self.context.load_cert_chain(self._folder / CHAIN, self._folder / KEY, "")
        except (OSError, ssl.SSLError) as error:
            log.error(
                "The new certificate in %s cannot be used, so the old one stays: %s",
                self._folder,
                type(error).__name__,
            )
            return False
        self._loaded = found
        log.info("The certificate in %s was renewed", self._folder)
        return True

    def keep_looking(self) -> None:
        """Look every minute until `stop`, in the background."""

        def look() -> None:
            while not self._stopped.wait(LOOK_EVERY):
                self.look_again()

        threading.Thread(target=look, name="certificate", daemon=True).start()

    def stop(self) -> None:
        """Look no more."""
        self._stopped.set()

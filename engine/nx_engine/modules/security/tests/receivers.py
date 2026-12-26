"""A syslog receiver on this computer, whose connection can break. All events are made up."""

from __future__ import annotations

import contextlib
import socket
import ssl
import struct
import threading
from pathlib import Path
from typing import Final

RESET: Final = struct.pack("ii", 1, 0)
"""SO_LINGER with no time: closing then breaks the connection, as when the computer goes down."""


class SyslogReceiver:
    """Reads messages with their length in front (RFC 5425, section 4.3)."""

    def __init__(self, certificate: Path | None = None, *, port: int = 0) -> None:
        self.received: list[str] = []
        self.break_after: int | None = None
        """Break the next connection when this many messages have arrived."""
        self.hangs = False
        """Read everything, and never close."""
        self._context: ssl.SSLContext | None = None
        if certificate:
            self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self._context.load_cert_chain(certificate)
        self._server = socket.create_server(("127.0.0.1", port))
        self.port: int = self._server.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def close(self) -> None:
        # Without `shutdown` the thread that waits in `accept` keeps the port open.
        with contextlib.suppress(OSError):  # Windows refuses it, and `close` is enough there.
            self._server.shutdown(socket.SHUT_RDWR)
        self._server.close()

    def _serve(self) -> None:
        while True:
            try:
                connection, _ = self._server.accept()
            except OSError:
                return
            try:
                if self._context:
                    connection = self._context.wrap_socket(connection, server_side=True)
                self._read(connection)
            except OSError:
                connection.close()

    def _read(self, connection: socket.socket) -> None:
        file = connection.makefile("rb")
        count = 0
        while length := _length(file):
            self.received.append(file.read(length).decode())
            count += 1
            if self.break_after is not None and count >= self.break_after:
                self.break_after = None
                connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, RESET)
                file.close()
                connection.close()
                return
        if self.hangs:
            threading.Event().wait(5)
        file.close()
        connection.close()


def _length(file: object) -> int:
    digits = b""
    while (one := file.read(1)) and one != b" ":  # type: ignore[attr-defined]
        digits += one
    return int(digits or 0)

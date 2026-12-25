"""Looks at every connection of a team server, and says which ones are not encrypted.

It does not believe the settings: it asks the database how the connections of the app are, and tries TLS at
every other place. A place that speaks TLS could still answer without it as well. The app never asks it to,
because the network guard of a server refuses every address without encryption.
"""

from __future__ import annotations

import logging
import socket  # egress: only inside a permit
import ssl
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Final
from urllib.parse import urlsplit

import sqlalchemy as sa

from nx_engine.contracts.security import EgressPurpose, EgressRefusedError, EgressRule
from nx_engine.core import db, host, outside
from nx_engine.core.settings import Bucket, ServerSettings
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.egress import network
from nx_engine.modules.security.egress.addresses import CLOUD_HOST, LOOPBACK_HOSTS
from nx_engine.modules.security.egress.service import EgressService

_log = logging.getLogger(__name__)

TIME_LIMIT: Final = 5.0
"""Seconds for each place (proposed)."""
_BY_THEMSELVES: Final = {
    22: "SSH always encrypts.",
    587: "The app sends a message only after the mail server has switched to TLS (STARTTLS).",
}
_SMB: Final = 445


class LinkState(StrEnum):
    ENCRYPTED = "encrypted"
    PLAIN = "plain"
    NOT_SEEN = "not_seen"
    """It did not answer, or the app cannot look at it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Link:
    title: str
    address: str
    state: LinkState
    says: str


class Scan:
    def __init__(self, egress: EgressService, audit: AuditService) -> None:
        self._egress = egress
        self._audit = audit

    def run(self) -> Sequence[Link]:
        server = host.current().server
        found = [*(self._own(server) if server else ()), *self._outgoing()]
        plain = [it.address for it in found if it.state is LinkState.PLAIN]
        self._audit.record(
            "security.connections_scanned", "server", "server",
            {
                "encrypted": sum(it.state is LinkState.ENCRYPTED for it in found),
                "not_encrypted": len(plain),
                "not_seen": sum(it.state is LinkState.NOT_SEEN for it in found),
            },
        )  # fmt: skip
        return found

    # -- the parts of the server ------------------------------------------------------------------------ #

    def _own(self, server: ServerSettings) -> Iterator[Link]:
        yield self._database(server)
        yield self._bucket("The storage", server.bucket)
        if server.backup:
            yield self._bucket("The backups", server.backup.bucket)
        yield self._door(server.port)

    @staticmethod
    def _database(server: ServerSettings) -> Link:
        title, address = "The database", f"{server.database.host}:{server.database.port}"
        with db.read_session() as session:
            # https://www.postgresql.org/docs/current/monitoring-stats.html#MONITORING-PG-STAT-SSL-VIEW
            row = session.execute(
                sa.text(
                    "SELECT count(*), count(*) FILTER (WHERE ssl), min(version) FROM pg_stat_ssl "
                    "JOIN pg_stat_activity USING (pid) WHERE usename = current_user "
                    "AND client_addr IS NOT NULL"
                )
            ).one()
        every, encrypted, version = int(row[0]), int(row[1]), str(row[2] or "")
        if every and every == encrypted:
            says = f"The database says that all {every} connections of the app use {version}."
            return Link(title=title, address=address, state=LinkState.ENCRYPTED, says=says)
        says = (
            f"The database says that {every - encrypted} of {every} connections are not encrypted."
        )
        return Link(title=title, address=address, state=LinkState.PLAIN, says=says)

    def _bucket(self, title: str, bucket: Bucket) -> Link:
        if bucket.endpoint is None:
            says = "Amazon S3, which the app reaches only with https."
            return Link(title=title, address=bucket.name, state=LinkState.ENCRYPTED, says=says)
        parts = urlsplit(bucket.endpoint)
        name, port = parts.hostname or "", parts.port or (443 if parts.scheme == "https" else 80)
        if parts.scheme != "https":
            says = "Its address begins with http://."
            return Link(title=title, address=f"{name}:{port}", state=LinkState.PLAIN, says=says)
        return self._look(title, name, port, [name], lambda: outside.connecting(name))

    def _door(self, port: int) -> Link:
        """What stands in front of the server, such as an ingress, speaks TLS with the people. This looks at the
        way from there to here."""
        title = "From the entrance of the cluster to this server"
        return self._look(
            title, "127.0.0.1", port, ["127.0.0.1"],
            lambda: self._egress.connection(f"tls://127.0.0.1:{port}", EgressPurpose.LOCAL_PROCESS),
            verify=False,
        )  # fmt: skip

    # -- every address that somebody has allowed ---------------------------------------------------------- #

    def _outgoing(self) -> Iterator[Link]:
        seen: set[tuple[str, int]] = set()
        for rule in self._egress.rules():
            if rule.host in LOOPBACK_HOSTS or (rule.host, rule.port) in seen:
                continue
            seen.add((rule.host, rule.port))
            yield self._rule(rule)

    def _rule(self, rule: EgressRule) -> Link:
        title, address = rule.note or rule.purpose.value, f"{rule.host}:{rule.port}"
        if says := _BY_THEMSELVES.get(rule.port):
            return Link(title=title, address=address, state=LinkState.ENCRYPTED, says=says)
        unseen: str | None = None
        if rule.host == CLOUD_HOST:
            unseen = "The cloud answers here inside this computer. Nothing goes through a network."
        elif rule.host.startswith("*."):
            unseen = "It stands for many computers. The app refuses each one without encryption."
        elif rule.port == _SMB:
            unseen = "A file share encrypts only when its server does. Switch that on there."
        if unseen:
            return Link(title=title, address=address, state=LinkState.NOT_SEEN, says=unseen)
        url = f"tls://{rule.host}:{rule.port}"
        try:
            permit = self._egress.check(url, rule.purpose)
        except EgressRefusedError as error:
            return Link(title=title, address=address, state=LinkState.NOT_SEEN, says=error.detail)
        return self._look(
            title, rule.host, rule.port, permit.addresses,
            lambda: self._egress.connection(url, rule.purpose),
        )  # fmt: skip

    # -- one look --------------------------------------------------------------------------------------------- #

    def _look(
        self,
        title: str,
        name: str,
        port: int,
        addresses: Sequence[str],
        permit: Callable[[], AbstractContextManager[object]],
        *,
        verify: bool = True,
    ) -> Link:
        def link(state: LinkState, says: str) -> Link:
            return Link(title=title, address=f"{name}:{port}", state=state, says=says)

        context = network.trusted_certificates(self._egress.certificate_file)
        if not verify:
            context = ssl.create_default_context()
            context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
        try:
            with (
                permit(),
                socket.create_connection(  # egress: only an address of the permit
                    (addresses[0], port), TIME_LIMIT
                ) as raw,
            ):
                try:
                    with context.wrap_socket(raw, server_hostname=name) as made:
                        return link(LinkState.ENCRYPTED, f"It speaks {made.version()}.")
                except ssl.SSLCertVerificationError:
                    return link(
                        LinkState.NOT_SEEN,
                        "Its certificate is not valid, so the app does not use it.",
                    )
                except (ssl.SSLError, ConnectionError, TimeoutError):
                    return link(LinkState.PLAIN, "It answers, and does not speak TLS.")
        except EgressRefusedError as error:
            return link(LinkState.NOT_SEEN, error.detail)
        except (OSError, IndexError):
            return link(LinkState.NOT_SEEN, "It did not answer.")

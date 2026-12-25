"""The server that reads documents, when the company runs one (SRC-11).

It gets whole documents, so nothing is sent before a person has seen the address and said yes.
There is one for the whole workspace.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select

from nx_engine.contracts.security import Actor, EgressRefusedError
from nx_engine.contracts.sources import SourcesError
from nx_engine.modules.sources.connect import Address
from nx_engine.modules.sources.languages import ReadingChoice
from nx_engine.modules.sources.models import ReaderServerRow, SourceRow
from nx_engine.modules.sources.parsing.tika import PURPOSE, TikaParser
from nx_engine.modules.sources.ports import Ports
from nx_engine.modules.sources.readers import (
    GROUP_LABELS,
    READERS,
    ReaderChoiceError,
    ReaderKind,
    group_of,
)

NOTE = "Tika server that reads documents"
_ONLY_ONE = "tika"
_PORTS = {"https": 443, "http": 80}


class ServerAddressError(SourcesError):
    code = "sources.reader_server_not_valid"
    status = 422


class NotConfirmedError(SourcesError):
    code = "sources.reader_server_not_confirmed"
    status = 422


class ReaderServer:
    def __init__(self, ports: Ports) -> None:
        self._ports = ports
        self.parser = TikaParser(ports.security, self.address)

    def now(self) -> ReaderServerRow | None:
        with self._ports.read_session() as session:
            return session.get(ReaderServerRow, _ONLY_ONE)

    def address(self) -> str | None:
        row = self.now()
        return row.address if row is not None else None

    def check_choice(self, reading: ReadingChoice | None) -> None:
        """A source can only use the server when there is one."""
        if reading is not None and ReaderKind.SERVER in reading.readers.values():
            self.check_reader(ReaderKind.SERVER)

    def check_reader(self, reader: str | None, media_type: str | None = None) -> None:
        """``None`` is the reader of the source, which was checked before."""
        if reader is None:
            return
        about = READERS.get(ReaderKind(reader)) if reader in list(ReaderKind) else None
        if about is None:
            raise ReaderChoiceError(
                f"There is no reader “{reader}”.", "Choose a reader from the list."
            )
        if about.kind is ReaderKind.SERVER and self.now() is None:
            raise ReaderChoiceError(
                "No Tika server is set up.", "Set it up under “Readers”, or choose another reader."
            )
        group = group_of(media_type) if media_type is not None else None
        if group is not None and group not in about.reads:
            raise ReaderChoiceError(
                f"“{about.label}” does not read this type: {GROUP_LABELS[group]}.",
                "Choose another reader for it.",
            )

    def can_read(self, reader: str | None, media_type: str) -> bool:
        try:
            self.check_reader(reader, media_type)
        except ReaderChoiceError:
            return False
        return True

    def used_by(self) -> int:
        """How many sources send documents to it."""
        with self._ports.read_session() as session:
            choices = session.scalars(
                select(SourceRow.reading).where(SourceRow.removed_at.is_(None))
            )
            return sum(_uses_server(choice) for choice in choices)

    def connect(
        self, address: str, *, is_inside: bool, confirmed: bool, actor: Actor | None = None
    ) -> ReaderServerRow:
        """Saves the address when a server answers there. ``confirmed`` is the yes of a person who
        was told that whole documents are sent to it."""
        clean, place = _checked(address, is_inside=is_inside)
        if not confirmed:
            raise NotConfirmedError(
                f"Whole documents would be sent to {place.name}, and nobody has said yes to that.",
                "Read what is sent, and confirm it.",
            )
        before = self.now()
        rule = self._allow(place)
        try:
            version = self.parser.version(clean)
        except SourcesError:
            if before is None or before.rule_id != rule:
                self._ports.security.egress.take_back(rule)
            raise
        now = self._ports.now()
        row = ReaderServerRow(
            id=_ONLY_ONE,
            address=clean,
            is_inside=is_inside,
            rule_id=rule,
            version=version,
            confirmed_by=(actor or self._ports.security.identity.current()).name,
            confirmed_at=now,
        )
        with self._ports.session() as session:
            session.merge(row)
            self._ports.security.audit.record(
                "sources.reader_server_connected",
                "reader",
                _ONLY_ONE,
                {"host": place.host, "port": place.port, "is_inside": is_inside},
                actor=actor,
                session=session,
            )
        if before is not None and before.rule_id != rule:
            self._ports.security.egress.take_back(before.rule_id)
        return row

    def disconnect(self, *, actor: Actor | None = None) -> None:
        """Documents that should be read there wait until there is a server again, or until their
        source has another reader."""
        with self._ports.session() as session:
            row = session.get(ReaderServerRow, _ONLY_ONE)
            if row is None:
                return
            rule = row.rule_id
            session.delete(row)
            self._ports.security.audit.record(
                "sources.reader_server_disconnected",
                "reader",
                _ONLY_ONE,
                {"host": str(urlsplit(row.address).hostname)},
                actor=actor,
                session=session,
            )
        self._ports.security.egress.take_back(rule)

    def _allow(self, place: Address) -> str:
        egress = self._ports.security.egress
        known = next(
            (
                rule.id
                for rule in egress.rules()
                if (rule.purpose, rule.host, rule.port) == (PURPOSE, place.host, place.port)
                and (rule.internal or not place.internal)
                and rule.note == NOTE
            ),
            None,
        )
        if known is not None:
            return known
        try:
            rule = egress.allow(place.host, place.port, PURPOSE, internal=place.internal, note=NOTE)
        except EgressRefusedError as error:
            raise ServerAddressError(error.detail, error.next_step) from error
        return rule.id


def _uses_server(reading: dict[str, Any]) -> bool:
    readers = (reading.get("settings") or {}).get("readers")
    return isinstance(readers, dict) and ReaderKind.SERVER.value in readers.values()


def _checked(address: str, *, is_inside: bool) -> tuple[str, Address]:
    clean = address.strip().rstrip("/")
    try:
        parts = urlsplit(clean)
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        parts, host, port = urlsplit(""), "", None
    if parts.scheme not in _PORTS or not host:
        raise ServerAddressError(
            "This is not the address of a server.", "Enter it like https://tika.company.example."
        )
    if parts.username or parts.password or parts.query or parts.fragment:
        raise ServerAddressError(
            "The address may only have a name, a port and a path.",
            "Leave out the name of a user, a password, and everything after “?” or “#”.",
        )
    if parts.scheme == "http" and not is_inside:
        raise ServerAddressError(
            "Documents may not go over the internet without encryption.",
            "Enter an address that starts with https, or say that the server is in your network.",
        )
    place = Address(host, port or _PORTS[parts.scheme], internal=is_inside)
    return clean, place


__all__ = ["ReaderServer"]

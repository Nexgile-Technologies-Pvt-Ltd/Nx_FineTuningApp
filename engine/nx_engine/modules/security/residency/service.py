"""The regions that the organisation chose, and where the parts of this server are.

The network guard asks here before every connection that carries data, so a job on another computer and a route
to a hosted model are refused before anything is sent. The storage and the database of a team server do not go
through its rules, so this file looks at them by itself: at the start, and when somebody changes the regions.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import BinaryIO, Final
from urllib.parse import urlsplit

from nx_engine.contracts.security import AuditCategory, OutsideRegionError
from nx_engine.core import host
from nx_engine.core.artifacts import SealedFile
from nx_engine.core.settings import Bucket
from nx_engine.modules.security.audit.service import AuditService
from nx_engine.modules.security.models import Sessions, SettingRow
from nx_engine.modules.security.residency.regions import (
    RegionNotValidError,
    clean_region,
    region_in,
    said,
)

_SETTING: Final = "residency"
_MOST: Final = 50


@dataclass(frozen=True, slots=True, kw_only=True)
class Part:
    """A part of this team server that has data."""

    id: str
    title: str
    address: str
    region: str | None
    is_known: bool
    """The address, or the setting of the cloud, says the region. Then nobody has to."""


@dataclass(frozen=True, slots=True)
class _Chosen:
    regions: tuple[str, ...] = ()
    places: Mapping[str, str] | None = None
    """What an admin said about parts whose address does not say it: `<part> <address>` and the region. With
    the address, so that another database is a new question."""


class ResidencyService:
    """Implements `nx_engine.contracts.security.Residency`."""

    def __init__(self, sessions: Sessions, audit: AuditService) -> None:
        self._sessions = sessions
        self._audit = audit
        self._chosen = self._read()
        self.on_change: Callable[[], None] = lambda: None

    @property
    def regions(self) -> tuple[str, ...]:
        return self._chosen.regions

    def check(self, region: str | None, what: str) -> None:
        if self.regions and region not in self.regions:
            raise OutsideRegionError(
                f"{what} is in {region}, and your organisation keeps its data in {said(self.regions)}."
                if region
                else f"Nobody has said in which region {what} is, and your organisation keeps its data in "
                f"{said(self.regions)}."
            )

    @property
    def problem(self) -> OutsideRegionError | None:
        """A part of this server that is not where it has to be. Then the server shows and writes nothing."""
        for part in self.parts() if self.regions else ():
            try:
                self.check(part.region, f"{part.title} ({part.address})")
            except OutsideRegionError as error:
                return error
        return None

    def parts(self) -> Sequence[Part]:
        return self._parts(self._chosen.places or {})

    def choose(self, regions: Sequence[str], places: Mapping[str, str]) -> None:
        """An empty list takes the limit away. `places` says where the parts are whose address does not."""
        wanted = tuple(dict.fromkeys(clean_region(it) for it in regions))
        if len(wanted) > _MOST:
            raise RegionNotValidError(f"More than {_MOST} regions are no limit any more.")
        before = self._chosen
        known = {it.id: it for it in self.parts()}
        stated = dict(before.places or {})
        for part_id, region in places.items():
            if (part := known.get(part_id)) is None:
                raise RegionNotValidError(
                    "This server has no such part.", next_step="Load the page again."
                )
            if part.is_known:
                continue
            key = f"{part.id} {part.address}"
            stated.pop(key, None)
            if region.strip():
                stated[key] = clean_region(region)
        chosen = _Chosen(wanted, stated)
        for part in self._parts(stated) if wanted else ():
            if part.region not in wanted:
                raise RegionNotValidError(
                    f"{part.title} ({part.address}) is in {part.region}."
                    if part.region
                    else f"{part.title} ({part.address}): nobody has said in which region it is.",
                    next_step="Nothing was changed. The app does not move data that is there already. Move it "
                    "first, or add its region.",
                )
        with self._sessions.session() as session:
            self._audit.record(
                "security.regions_changed", "server", "server",
                {"before": ", ".join(before.regions), "after": ", ".join(wanted)},
                category=AuditCategory.POLICY_CHANGE, session=session,
            )  # fmt: skip
            value = json.dumps({"regions": wanted, "places": stated})
            session.merge(SettingRow(name=_SETTING, value=value))
        self._chosen = chosen
        self.on_change()

    def _read(self) -> _Chosen:
        with self._sessions.read_session() as session:
            row = session.get(SettingRow, _SETTING)
            found = json.loads(row.value) if row else {}
        return _Chosen(tuple(found.get("regions", ())), found.get("places", {}))

    @staticmethod
    def _parts(places: Mapping[str, str]) -> Sequence[Part]:
        server = host.current().server
        if server is None:
            return ()

        def part(part_id: str, title: str, address: str, known: str | None) -> Part:
            region = known or places.get(f"{part_id} {address}")
            return Part(
                id=part_id, title=title, address=address, region=region, is_known=known is not None
            )

        found = [
            part("server", "This server", server.installation, None),
            part("database", "The database", server.database.host, region_in(server.database.host)),
            part("storage", "The storage", *_place_of(server.bucket)),
        ]
        if server.backup:
            found.append(part("backup", "The backups", *_place_of(server.backup.bucket)))
        return found


class NoWay:
    """In place of the encryption of the stored files. The core reads, writes and starts jobs only with it."""

    def __init__(self, problem: OutsideRegionError) -> None:
        self._problem = problem

    def _refuse(self) -> OutsideRegionError:
        return OutsideRegionError(self._problem.detail, next_step=self._problem.next_step)

    def writer(self, target: BinaryIO) -> SealedFile:
        raise self._refuse()

    def reader(self, source: BinaryIO, name: str) -> BinaryIO:
        source.close()
        raise self._refuse()

    def __reduce__(self) -> tuple[object, ...]:
        raise self._refuse()


def _place_of(bucket: Bucket) -> tuple[str, str | None]:
    """Without an address of its own it is Amazon S3, in the region of the setting."""
    if bucket.endpoint is None:
        return f"Amazon S3, {bucket.name}", bucket.region
    name = urlsplit(bucket.endpoint).hostname or bucket.endpoint
    return f"{name}, {bucket.name}", region_in(name)

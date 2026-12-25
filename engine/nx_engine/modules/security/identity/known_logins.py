"""Who and which groups the app knows from the login service. `sources` asks it whether somebody who may
read a document at its source still has an account (#79)."""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence

import sqlalchemy as sa

from nx_engine.contracts.security import DirectoryGroup
from nx_engine.modules.security.identity.scim.directory import Directory
from nx_engine.modules.security.identity.scim.messages import email_of, name_of
from nx_engine.modules.security.models import PersonRow, Sessions, SyncedGroupRow, SyncedPersonRow


class KnownLogins:
    """Implements `nx_engine.contracts.security.Directory`."""

    def __init__(self, sessions: Sessions, directory: Directory) -> None:
        self._sessions = sessions
        self._directory = directory

    def find(self, logins: Collection[str]) -> Mapping[str, str]:
        wanted = {it.strip().lower(): it for it in logins}
        found = {
            wanted[key]: group.name
            for group in self.groups()
            for key in (group.login.lower(), group.name.lower())
            if key in wanted
        }
        return found | {
            wanted[email]: name for email, name in self._people().items() if email in wanted
        }

    def _people(self) -> dict[str, str]:
        with self._sessions.read_session() as session:
            listed = session.scalars(sa.select(SyncedPersonRow.data).where(
                SyncedPersonRow.active, SyncedPersonRow.paused.is_(False)
            ))  # fmt: skip
            found = {
                email.lower(): name_of(kept)
                for kept in map(json.loads, listed)
                for email in {email_of(kept), str(kept["userName"])}
                if email and "@" in email
            }
            signed_in = session.execute(
                sa.select(
                    PersonRow.email, PersonRow.name, PersonRow.provider_id, PersonRow.subject
                ).where(PersonRow.email.is_not(None))
            ).all()
        for email, name, provider_id, subject in signed_in:
            key = (email or "").lower()
            if (
                key
                and key not in found
                and not self._directory.standing(provider_id, subject).refusal
            ):
                found[key] = name
        return found

    def groups(self) -> Sequence[DirectoryGroup]:
        with self._sessions.read_session() as session:
            listed = session.scalars(sa.select(SyncedGroupRow)).all()
            found = {it.external_id or it.name: it.name for it in listed}
            known = found.keys() | set(found.values())
            said = session.scalars(sa.select(PersonRow.groups).where(PersonRow.groups.is_not(None)))
            # Without a list, the app knows only the groups that somebody had at a sign-in.
            for name in {name for text in said if text for name in json.loads(text)} - known:
                found[name] = name
        groups = [DirectoryGroup(login=login, name=name) for login, name in found.items()]
        return sorted(groups, key=lambda it: (it.name.lower(), it.login))

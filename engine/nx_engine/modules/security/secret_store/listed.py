"""The list of secrets in the workspace database."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select

from nx_engine.modules.security.models import SecretRow, Sessions
from nx_engine.modules.security.secret_store.service import ListedSecret


class DatabaseList:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    def all(self) -> Sequence[ListedSecret]:
        with self._sessions.read_session() as session:
            return [_listed(row) for row in session.scalars(select(SecretRow))]

    def find(self, name: str) -> ListedSecret | None:
        with self._sessions.read_session() as session:
            row = session.get(SecretRow, name)
            return _listed(row) if row else None

    def save(self, secret: ListedSecret) -> None:
        with self._sessions.session() as session:
            session.merge(
                SecretRow(
                    name=secret.name,
                    label=secret.label,
                    screen_path=secret.screen_path,
                    version=secret.version,
                    parts=secret.parts,
                    updated_at=secret.updated_at,
                    reference=secret.reference,
                )
            )

    def remove(self, name: str) -> None:
        with self._sessions.session() as session:
            row = session.get(SecretRow, name)
            if row is not None:
                session.delete(row)


def _listed(row: SecretRow) -> ListedSecret:
    return ListedSecret(
        name=row.name,
        label=row.label,
        screen_path=row.screen_path,
        version=row.version,
        parts=row.parts,
        updated_at=row.updated_at,
        reference=row.reference,
    )

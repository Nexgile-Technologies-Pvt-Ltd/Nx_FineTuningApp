"""The addresses that the user allowed, and the few settings around them."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import select

from nx_engine.contracts.security import EgressPurpose, EgressRule
from nx_engine.core.ids import new_id
from nx_engine.modules.security.egress.addresses import covers
from nx_engine.modules.security.models import EgressRuleRow, Sessions, SettingRow
from nx_engine.modules.security.residency.regions import region_in

OFFLINE_MODE = "egress.offline"
PROXY = "egress.proxy"
CERTIFICATE_FILE = "egress.certificate_file"


class Rules:
    def __init__(self, sessions: Sessions) -> None:
        self._sessions = sessions

    def all(self) -> Sequence[EgressRule]:
        with self._sessions.read_session() as session:
            return [_rule(row) for row in session.scalars(select(EgressRuleRow))]

    def find(self, purpose: EgressPurpose, host: str, port: int) -> EgressRule | None:
        """The rule for this connection. The exact name comes before a star."""
        with self._sessions.read_session() as session:
            rows = session.scalars(
                select(EgressRuleRow).where(
                    EgressRuleRow.purpose == purpose.value, EgressRuleRow.port == port
                )
            )
            fitting = [_rule(row) for row in rows if covers(row.host, host)]
        fitting.sort(key=lambda rule: (rule.host.startswith("*."), -len(rule.host)))
        return fitting[0] if fitting else None

    def get(self, rule_id: str) -> EgressRule | None:
        with self._sessions.read_session() as session:
            row = session.get(EgressRuleRow, rule_id)
            return _rule(row) if row else None

    def save(
        self, purpose: EgressPurpose, host: str, port: int, *, internal: bool, note: str
    ) -> EgressRule:
        with self._sessions.session() as session:
            row = session.scalars(
                select(EgressRuleRow).where(
                    EgressRuleRow.purpose == purpose.value,
                    EgressRuleRow.host == host,
                    EgressRuleRow.port == port,
                )
            ).one_or_none()
            if row is None:
                row = EgressRuleRow(
                    id=new_id(),
                    purpose=purpose.value,
                    host=host,
                    port=port,
                    managed=False,
                    added_at=datetime.now(UTC),
                )
                session.add(row)
            row.internal = internal
            row.note = note
            session.flush()
            return _rule(row)

    def place(self, rule_id: str, region: str | None) -> None:
        with self._sessions.session() as session:
            row = session.get(EgressRuleRow, rule_id)
            if row is not None:
                row.region = region

    def remove(self, rule_id: str) -> None:
        with self._sessions.session() as session:
            row = session.get(EgressRuleRow, rule_id)
            if row is not None:
                session.delete(row)

    def setting(self, name: str) -> str | None:
        with self._sessions.read_session() as session:
            row = session.get(SettingRow, name)
            return row.value if row else None

    def save_setting(self, name: str, value: str | None) -> None:
        with self._sessions.session() as session:
            row = session.get(SettingRow, name)
            if value is None:
                if row is not None:
                    session.delete(row)
            elif row is None:
                session.add(SettingRow(name=name, value=value))
            else:
                row.value = value


def _rule(row: EgressRuleRow) -> EgressRule:
    return EgressRule(
        id=row.id,
        purpose=EgressPurpose(row.purpose),
        host=row.host,
        port=row.port,
        internal=row.internal,
        note=row.note,
        added_at=row.added_at,
        managed=row.managed,
        region=region_in(row.host) or row.region,
    )

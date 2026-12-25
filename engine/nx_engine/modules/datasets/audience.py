"""Works out who may see everything that a dataset was made from, and who else could reach it (DAT-12).

Only calculation: no database and no network. `audience_service.py` asks for what this needs.

Each document has gates, and a person has to pass all of them. So the audience of a dataset is the people who pass
every gate of every document. The app says it in groups, because groups change every day. It looks at the people in them
only to check: is one group a part of another, and is anybody left at all?
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field

from nx_engine.contracts.datasets import Party, PartyKind
from nx_engine.contracts.sources import AccessState, DocumentAccess, Grant, GranteeKind, GrantOrigin

COMPANY = Party(kind=PartyKind.COMPANY, name="Everybody at the company")
ANYONE = Party(kind=PartyKind.ANYONE, name="Everybody, also outside the company")
PROJECT = Party(kind=PartyKind.PROJECT, name="The people of this project")

_ORDER = {kind: number for number, kind in enumerate(PartyKind)}


def key_of(party: Party) -> tuple[PartyKind, str]:
    """Two entries are the same person or group when this is the same. Never compare names."""
    return party.kind, (party.login or "").strip().casefold()


@dataclass(slots=True)
class Gate:
    """One list of people and groups, with the documents that have it."""

    parties: dict[tuple[PartyKind, str], Party] = field(default_factory=dict)
    documents: set[str] = field(default_factory=set)
    """Their IDs."""
    without_login: set[str] = field(default_factory=set)
    """Names on the list whose login nobody knows. They let nobody pass."""
    is_unknown: bool = False
    """Nobody knows who may see these documents."""

    @property
    def is_for_everybody(self) -> bool:
        return any(kind in (PartyKind.COMPANY, PartyKind.ANYONE) for kind, _ in self.parties)

    @property
    def digest(self) -> str:
        """The same for the same people and groups, also when names or members change."""
        lines = sorted(f"{kind.value} {login}" for kind, login in self.parties)
        return hashlib.sha256("\n".join(lines).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Gap:
    """Somebody who could call the model, and may not see some of the documents."""

    party: Party
    gate: Gate


class Rules:
    """Every different gate behind a dataset, and the members of the groups as far as a source names them."""

    def __init__(
        self,
        access: Iterable[DocumentAccess],
        *,
        rows_without_document: bool = False,
    ) -> None:
        self.gates: list[Gate] = []
        self.members: dict[str, set[str]] = {}
        gates: dict[str, Gate] = {}
        # Documents with the same access share one object, so 10,000 of them need one look.
        seen: dict[int, list[Gate]] = {}
        unknown = Gate(is_unknown=True)
        access = list(access)  # keeps the shared objects, so that no ID comes twice
        for one in access:
            if one.state is AccessState.UNKNOWN:
                unknown.documents.add(one.document_id)
                continue
            mine = seen.get(id(one.gates))
            if mine is None:
                mine = []
                for grants in one.gates:
                    gate = self._read(grants)
                    known = gates.setdefault(gate.digest, gate)
                    known.without_login |= gate.without_login
                    mine.append(known)
                seen[id(one.gates)] = mine
            for gate in mine:
                gate.documents.add(one.document_id)
        self.gates = list(gates.values())
        if unknown.documents or rows_without_document:
            self.gates.append(unknown)
        self.rows_without_document = rows_without_document

    def _read(self, grants: Iterable[Grant]) -> Gate:
        gate = Gate()
        for grant in grants:
            grantee, origin = grant.grantee, grant.origin
            # Whoever has a link can use it, and nobody knows who has it.
            if grantee.is_gone or origin is GrantOrigin.LINK:
                continue
            if grantee.kind is GranteeKind.COMPANY:
                party = COMPANY
            elif grantee.kind is GranteeKind.ANYONE:
                party = ANYONE
            elif not (grantee.login or "").strip():
                gate.without_login.add(grantee.name)
                continue
            else:
                kind = PartyKind.GROUP if grantee.kind is GranteeKind.GROUP else PartyKind.PERSON
                party = Party(kind=kind, name=grantee.name, login=grantee.login)
            key = key_of(party)
            gate.parties.setdefault(key, party)
            if grantee.members is not None:
                found = {login.strip().casefold() for login in grantee.members}
                self.members.setdefault(key[1], set()).update(found)
        return gate

    # The audience

    @property
    def is_known(self) -> bool:
        return not any(gate.is_unknown for gate in self.gates)

    @property
    def for_everybody(self) -> bool:
        return all(gate.is_for_everybody for gate in self.gates)

    @property
    def outside_too(self) -> bool:
        """Also people without an account at the company may see every document."""
        return all((PartyKind.ANYONE, "") in gate.parties for gate in self.gates)

    def limits(self) -> list[Gate]:
        """The gates that decide something, the narrowest first.

        One that is for everybody decides nothing. Neither does one that lets everybody pass whom another one lets pass.
        """
        limits = [gate for gate in self.gates if not gate.is_for_everybody]
        needed = [
            gate
            for gate in limits
            if not any(other.parties.keys() < gate.parties.keys() for other in limits)
        ]
        return sorted(needed, key=lambda gate: (not gate.is_unknown, self._size(gate), gate.digest))

    def allowed(self) -> list[Party]:
        """The groups that may see everything, and the people who may and are in none of these groups."""
        limits = self.limits()
        named = {key: party for gate in limits for key, party in gate.parties.items()}
        found = [
            party for party in named.values() if not any(self._stops(g, party) for g in limits)
        ]
        groups = [party for party in found if party.kind is PartyKind.GROUP]
        inside = {login for party in groups for login in self._people(party)}
        return sorted(
            (p for p in found if p.kind is PartyKind.GROUP or key_of(p)[1] not in inside),
            key=lambda party: (_ORDER[party.kind], party.name.casefold(), party.login or ""),
        )

    def people(self) -> set[str] | None:
        """Everybody who passes every gate, by login. None when a source does not name the members of a group, or
        when everybody at the company passes."""
        limits = self.limits()
        if not limits or any(self._passing(gate) is None for gate in limits):
            return None
        return set.intersection(*(self._passing(gate) or set() for gate in limits))

    def nobody_because(self) -> list[Gate]:
        """The gates that together let nobody pass, or an empty list when somebody passes or nobody can know it."""
        limits = self.limits()
        for gate in limits:
            if not gate.parties:
                return [gate]
        sets = [(gate, found) for gate in limits if (found := self._passing(gate)) is not None]
        if not sets:
            return []
        sets.sort(key=lambda one: len(one[1]))
        cause, left = [sets[0][0]], set(sets[0][1])
        while left:
            gate, least = min(
                ((gate, left & found) for gate, found in sets), key=lambda one: len(one[1])
            )
            if len(least) == len(left):
                return []
            cause.append(gate)
            left = least
        return cause

    # The people who can call the model

    def gaps(self, callers: Iterable[Party]) -> Iterator[Gap]:
        for party in callers:
            for gate in self.gates:
                if self._stops(gate, party):
                    yield Gap(party, gate)

    def _stops(self, gate: Gate, party: Party) -> bool:
        """Whether somebody of these people does not pass, or nobody can say it."""
        if party.kind is PartyKind.PROJECT or (PartyKind.ANYONE, "") in gate.parties:
            return False
        if party.kind is PartyKind.ANYONE:
            return True
        if gate.is_for_everybody:
            return False
        if party.kind is PartyKind.COMPANY:
            return True
        if key_of(party) in gate.parties:
            return False
        people = self._people(party)
        # Only a look at the people can show that one group is a part of another.
        return not people or not people <= self._reach(gate)

    def _people(self, party: Party) -> set[str]:
        login = key_of(party)[1]
        return {login} if party.kind is PartyKind.PERSON else self.members.get(login, set())

    def _reach(self, gate: Gate) -> set[str]:
        """Everybody whom the app knows to pass."""
        return {login for party in gate.parties.values() for login in self._people(party)}

    def _passing(self, gate: Gate) -> set[str] | None:
        """Everybody who passes. None when nobody knows all of them."""
        groups = (login for kind, login in gate.parties if kind is PartyKind.GROUP)
        return self._reach(gate) if all(login in self.members for login in groups) else None

    def _size(self, gate: Gate) -> int:
        passing = self._passing(gate)
        return len(gate.parties) * 1000 if passing is None else len(passing)


def narrow_first(gates: Sequence[Gate], names: Mapping[str, str], limit: int) -> list[str]:
    """The names of the documents behind these gates, each once."""
    found: dict[str, None] = {}
    for gate in gates:
        for name in sorted({names.get(it, it) for it in gate.documents}, key=str.casefold):
            found.setdefault(name)
            if len(found) == limit:
                return list(found)
    return list(found)

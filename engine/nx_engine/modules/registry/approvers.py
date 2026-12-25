"""Who may approve (REG-5): nobody their own work, whatever their roles are.

The desktop app has one user, who asks and decides. Each decision then says so. On the team
server a second person has to decide, and the rules are here.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from nx_engine.contracts.registry import GateMaker, GateRefusedError
from nx_engine.contracts.security import (
    Actor,
    ActorKind,
    Identity,
    OwnWorkError,
    Right,
    RightRequiredError,
    SecurityError,
)
from nx_engine.modules.registry.ports import People, Person

ANOTHER = "Ask another person who may approve in this project."


class Approvers:
    def __init__(self, *, identity: Identity, people: People, is_team: Callable[[], bool]) -> None:
        self._identity = identity
        self._people = people
        self.is_team = is_team

    def current(self) -> Actor:
        return self._identity.current()

    def check(
        self,
        actor: Actor,
        *,
        project_id: str,
        approve: bool,
        made_by: Sequence[GateMaker] = (),
        asked_by: Actor | None = None,
    ) -> None:
        """Raises when this person may not give this answer."""
        if not self.is_team():
            return
        if actor.kind is not ActorKind.USER or not actor.id:
            raise GateRefusedError(
                f"{actor.name} is not a person who has signed in, so this is no decision.",
                next_step="Sign in with your own account, and decide there.",
            )
        person = self._people.find(actor.id, project_id)
        if not self._has_right(actor, person, project_id):
            raise RightRequiredError(f"{actor.name} may not approve in this project.")
        if not approve:
            return
        if person is not None and person.is_shared:
            raise GateRefusedError(
                f"{actor.name} is an account that several people use. Nobody could say later who "
                "approved.",
                next_step="Sign in with your own account, and decide there.",
            )
        check_not_own_work(actor, made_by, asked_by)

    def check_not_own(self, project_id: str, made_by: Sequence[GateMaker]) -> None:
        """For a step without a gate that lets a version be used, such as accepting an import. The
        right for it was checked at the route."""
        self.check(self.current(), project_id=project_id, approve=True, made_by=made_by)

    def why_not(
        self, *, project_id: str, made_by: Sequence[GateMaker], asked_by: Actor
    ) -> str | None:
        """Why whoever looks at the page cannot approve. None when they can."""
        try:
            self.check(
                self.current(),
                project_id=project_id,
                approve=True,
                made_by=made_by,
                asked_by=asked_by,
            )
        except (GateRefusedError, SecurityError) as error:
            return error.detail
        return None

    def _has_right(self, actor: Actor, person: Person | None, project_id: str) -> bool:
        if actor.id == self.current().id:
            return self._identity.can(Right.APPROVE, project_id)
        return person is not None and Right.APPROVE in person.rights


def check_not_own_work(actor: Actor, made_by: Sequence[GateMaker], asked_by: Actor | None) -> None:
    did = [did for maker in made_by if maker.actor.id == actor.id for did in maker.did]
    if asked_by is not None and asked_by.id == actor.id:
        did.append("asked for this decision")
    if did:
        raise OwnWorkError(
            f"{actor.name} {in_words(did)}, so another person has to approve it.",
            next_step=ANOTHER,
        )


def in_words(parts: Sequence[str]) -> str:
    """ "trained it, changed its dataset and changed its tests"."""
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"

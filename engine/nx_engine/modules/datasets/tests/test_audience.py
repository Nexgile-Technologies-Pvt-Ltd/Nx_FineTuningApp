"""Who may see everything behind a dataset (E11.10). All people, groups and documents are made up."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from nx_engine.contracts.datasets import Party, PartyKind
from nx_engine.contracts.sources import (
    AccessState,
    DocumentAccess,
    Grant,
    Grantee,
    GranteeKind,
    GrantOrigin,
)
from nx_engine.modules.datasets.audience import ANYONE, COMPANY, PROJECT, Rules, narrow_first

NOW = datetime(2026, 12, 25, tzinfo=UTC)
ANA, BEN, CHI = (f"{name}@example.com" for name in ("ana", "ben", "chi"))


def group(name: str, *members: str, known: bool = True, **changes: object) -> Grant:
    values = {"id": name, "kind": GranteeKind.GROUP, "name": f"SAMPLE {name}", "login": name}
    who = Grantee(**(values | {"members": members if known else None} | changes))  # type: ignore[arg-type]
    return Grant(who, GrantOrigin.PLACE)


def person(login: str | None, name: str = "", **changes: object) -> Grant:
    values = {"id": login or name, "kind": GranteeKind.PERSON, "name": name or str(login)}
    return Grant(Grantee(**(values | {"login": login} | changes)), GrantOrigin.DOCUMENT)  # type: ignore[arg-type]


def everybody(
    kind: GranteeKind = GranteeKind.COMPANY, origin: GrantOrigin = GrantOrigin.PLACE
) -> Grant:
    return Grant(Grantee("all", kind, "Everybody"), origin)


def document(name: str, *gates: Sequence[Grant]) -> DocumentAccess:
    return DocumentAccess(name, AccessState.KNOWN, tuple(tuple(gate) for gate in gates))


def unknown(name: str) -> DocumentAccess:
    return DocumentAccess(name, AccessState.UNKNOWN)


def names(parties: Sequence[Party]) -> list[str]:
    return [party.login or party.name for party in parties]


def asks(kind: PartyKind, login: str) -> Party:
    return Party(kind=kind, name=login, login=login)


def refused(rules: Rules, party: Party) -> set[str]:
    return {name for gap in rules.gaps([party]) for name in gap.gate.documents}


def test_one_restricted_document_limits_the_whole_dataset() -> None:
    rules = Rules(
        [
            document("handbook", [everybody()]),
            document("prices", [group("sales", ANA, BEN), group("board", CHI)]),
            document("salaries", [group("board", CHI)]),
        ]
    )
    assert names(rules.allowed()) == ["board"]
    assert not rules.for_everybody and rules.is_known
    assert narrow_first(rules.limits(), {}, 5) == ["salaries"]
    assert refused(rules, asks(PartyKind.GROUP, "sales")) == {"salaries"}
    assert refused(rules, COMPANY) == {"prices", "salaries"}
    assert not refused(rules, asks(PartyKind.GROUP, "board"))


def test_a_dataset_without_limits_is_for_everybody() -> None:
    rules = Rules(
        [document("handbook", [everybody()]), document("site", [everybody(GranteeKind.ANYONE)])]
    )
    assert (rules.for_everybody, rules.outside_too, rules.limits()) == (True, False, [])
    assert not refused(rules, COMPANY)
    assert refused(rules, ANYONE) == {"handbook"}
    only_site = Rules([document("site", [everybody(GranteeKind.ANYONE)])])
    assert only_site.outside_too and not refused(only_site, ANYONE)


def test_a_group_inside_a_group_passes() -> None:
    """`members` has the people of every group inside. So the check finds the small group in the large one."""
    rules = Rules(
        [
            document("plan", [group("all-sales", ANA, BEN, CHI)]),
            document("offer", [group("sales-north", ANA, BEN)]),
        ]
    )
    assert names(rules.allowed()) == ["sales-north"]
    assert rules.people() == {ANA, BEN}
    assert not refused(rules, asks(PartyKind.GROUP, "sales-north"))
    assert refused(rules, asks(PartyKind.GROUP, "all-sales")) == {"offer"}
    # A person passes through any of their groups.
    assert not refused(rules, asks(PartyKind.PERSON, ANA.upper()))
    assert refused(rules, asks(PartyKind.PERSON, CHI)) == {"offer"}


def test_the_groups_stay_the_same_when_their_people_change() -> None:
    """Corner case: groups change every day. The audience names groups, and people only count for the check."""

    def rules(*members: str) -> Rules:
        return Rules(
            [
                document("plan", [group("sales", *members)]),
                document("offer", [group("sales", *members)]),
            ]
        )

    before, after = rules(ANA), rules(BEN, CHI)
    assert before.allowed() == after.allowed()
    assert [gate.digest for gate in before.gates] == [gate.digest for gate in after.gates]
    assert (before.people(), after.people()) == ({ANA}, {BEN, CHI})


def test_nobody_may_see_everything_and_the_documents_that_cause_it_are_named() -> None:
    rules = Rules(
        [
            document("handbook", [group("all", ANA, BEN, CHI)]),
            document("salaries", [group("hr", ANA)]),
            document("contracts", [group("legal", BEN)]),
        ]
    )
    assert rules.allowed() == [] and rules.people() == set()
    cause = rules.nobody_because()
    assert {name for gate in cause for name in gate.documents} == {"salaries", "contracts"}


def test_three_lists_can_leave_nobody_although_two_of_them_do_not() -> None:
    rules = Rules(
        [
            document("one", [group("a", ANA, BEN)]),
            document("two", [group("b", BEN, CHI)]),
            document("three", [group("c", ANA, CHI)]),
        ]
    )
    assert {name for gate in rules.nobody_because() for name in gate.documents} == {
        "one",
        "two",
        "three",
    }


def test_an_empty_gate_lets_only_the_project_pass() -> None:
    rules = Rules([document("notes", []), document("handbook", [everybody()])])
    assert rules.is_known and not rules.for_everybody
    assert [gate.documents for gate in rules.nobody_because()] == [{"notes"}]
    assert refused(rules, asks(PartyKind.PERSON, ANA)) == {"notes"}
    assert not refused(rules, PROJECT)


def test_unknown_permissions_count_as_restricted() -> None:
    rules = Rules([document("handbook", [everybody()]), unknown("scan")])
    assert not rules.is_known and not rules.for_everybody
    assert rules.allowed() == []
    assert [gate.documents for gate in rules.nobody_because()] == [{"scan"}]
    assert refused(rules, COMPANY) == {"scan"}
    assert not refused(rules, PROJECT)


def test_rows_that_name_no_document_count_as_restricted() -> None:
    rules = Rules([document("handbook", [everybody()])], rows_without_document=True)
    assert not rules.is_known
    assert [gap.gate.is_unknown for gap in rules.gaps([COMPANY])] == [True]


def test_who_is_in_both_groups_passes_and_the_app_does_not_say_nobody() -> None:
    """The sources do not name the members, so nobody can know whether somebody is left."""
    rules = Rules(
        [document("a", [group("one", known=False)]), document("b", [group("two", known=False)])]
    )
    assert rules.allowed() == [] and rules.people() is None and rules.nobody_because() == []
    assert len(rules.limits()) == 2
    assert refused(rules, asks(PartyKind.GROUP, "one")) == {"b"}


def test_a_person_has_to_pass_every_gate_of_a_page() -> None:
    """Confluence: the space, and the restriction of the page."""
    rules = Rules([document("page", [group("space", ANA, BEN)], [person(BEN), person(CHI)])])
    assert names(rules.allowed()) == [BEN]
    assert not refused(rules, asks(PartyKind.PERSON, BEN))
    assert refused(rules, asks(PartyKind.PERSON, ANA)) == refused(
        rules, asks(PartyKind.PERSON, CHI)
    )


def test_links_deleted_accounts_and_unknown_logins_let_nobody_pass() -> None:
    rules = Rules(
        [
            document(
                "plan",
                [
                    everybody(origin=GrantOrigin.LINK),
                    person(ANA, is_gone=True),
                    person(None, "Site owners"),
                    person(BEN),
                ],
            )
        ]
    )
    (gate,) = rules.limits()
    assert names(rules.allowed()) == [BEN]
    assert gate.without_login == {"Site owners"}
    assert refused(rules, asks(PartyKind.PERSON, ANA)) == {"plan"}


def test_a_person_in_an_allowed_group_is_not_named_again() -> None:
    rules = Rules([document("plan", [group("sales", ANA), person(ANA), person(BEN)])])
    assert names(rules.allowed()) == [BEN, "sales"]


def test_a_list_that_another_one_makes_useless_is_left_out() -> None:
    rules = Rules(
        [
            document("wide", [group("a", ANA), group("b", BEN), group("c", CHI)]),
            document("narrow", [group("a", ANA)]),
            document("same", [group("a", ANA)]),
        ]
    )
    assert [sorted(gate.documents) for gate in rules.limits()] == [["narrow", "same"]]

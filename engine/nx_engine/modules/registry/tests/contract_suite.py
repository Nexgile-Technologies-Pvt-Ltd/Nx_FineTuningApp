"""Checks that the fake and the real registry both have to pass."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace

import pytest

from nx_engine.contracts.registry import (
    ALLOWED_CHANGES,
    AudienceNotAllowedError,
    BaseModelMismatchError,
    Direction,
    FileRole,
    FilesDeletedError,
    Health,
    InvalidCursorError,
    InvalidVersionError,
    LoadPurpose,
    NodeKind,
    NotReleasedError,
    Registry,
    RegistryError,
    RunAlreadyRegisteredError,
    Score,
    ScoreAgainst,
    StatusChange,
    StatusChangeRefusedError,
    StatusConflictError,
    TraceNotFoundError,
    Version,
    VersionDamagedError,
    VersionInUseError,
    VersionNotFoundError,
    VersionOrigin,
    VersionStatus,
    trained_version,
)
from nx_engine.contracts.security import Actor, ActorKind
from nx_engine.fakes.registry import (
    SAMPLE_DATASET_VERSION_ID,
    SAMPLE_LINE_ID,
    SAMPLE_START,
    sample_build,
    sample_digest,
    sample_new_version,
)

S = VersionStatus
DANA = Actor(kind=ActorKind.USER, name="Dana Sample")


@dataclass
class Harness:
    """A registry without versions, and what a test has to arrange around it."""

    registry: Registry
    allow: Callable[[str], None]
    """The version has a valid release."""
    disallow: Callable[[str], None]
    """The release has ended."""
    damage: Callable[[str], None]
    """One of the files is gone, and the registry has noticed."""
    open_to: Callable[[str, bool], None]
    """Everybody can ask the models of the line, or only the people of the project. Not everybody
    may see what the version learned from."""

    def add(self, run_id: str, *, released: bool = True) -> Version:
        version = self.registry.register(sample_new_version(run_id))
        if released:
            self.allow(version.id)
        return version

    def move(self, version_id: str, status: VersionStatus, **more: object) -> StatusChange:
        return self.registry.set_status(
            version_id,
            status,
            actor=DANA,
            reason="A reason.",
            **more,  # type: ignore[arg-type]
        )

    def bring_to(self, run_id: str, status: VersionStatus) -> Version:
        """A new version in this state, in a line that was empty."""
        version = self.add(run_id)
        path: dict[VersionStatus, list[VersionStatus]] = {
            S.CANDIDATE: [],
            S.SHADOW: [S.SHADOW],
            S.CANARY: [S.CANARY],
            S.LIVE: [S.LIVE],
            S.ROLLBACK_TARGET: [S.LIVE, S.ROLLBACK_TARGET],
            S.RETIRED: [S.RETIRED],
        }
        for step in path[status]:
            self.move(version.id, step, traffic_percent=10 if step is S.CANARY else None)
        return self.registry.get(version.id)


class VersionsSuite:
    """Subclass each suite and give a fixture ``harness``."""

    # register

    def test_a_run_becomes_one_candidate(self, harness: Harness) -> None:
        new = sample_new_version("run-1")
        version = harness.registry.register(new)
        assert (version.status, version.number, version.name) == (S.CANDIDATE, 1, "v1")
        assert version.traffic_percent == 0
        assert version.health is Health.OK
        assert (version.base, version.method) == (new.base, new.method)
        assert (version.datasets, version.files) == (tuple(new.datasets), tuple(new.files))
        assert (version.owner_name, version.settings) == (new.owner_name, new.settings)
        assert version.is_adapter
        assert harness.registry.get(version.id) == version

    def test_the_same_event_twice_gives_the_same_version(self, harness: Harness) -> None:
        first = harness.registry.register(sample_new_version("run-1"))
        second = harness.registry.register(sample_new_version("run-1"))
        assert second.id == first.id
        assert len(harness.registry.list_versions(SAMPLE_LINE_ID).items) == 1

    def test_the_same_event_at_the_same_time_gives_one_version(self, harness: Harness) -> None:
        results = _at_once(8, lambda _: harness.registry.register(sample_new_version("run-1")).id)
        assert len(set(results)) == 1
        assert len(harness.registry.list_versions(SAMPLE_LINE_ID).items) == 1

    def test_the_same_run_with_other_files_is_refused(self, harness: Harness) -> None:
        new = sample_new_version("run-1")
        harness.registry.register(new)
        changed = replace(new.files[0], digest=sample_digest("something else"))
        with pytest.raises(RunAlreadyRegisteredError, match="v1"):
            harness.registry.register(replace(new, files=(changed, *new.files[1:])))

    def test_numbers_go_up_in_each_line(self, harness: Harness) -> None:
        numbers = [harness.add(f"run-{n}").number for n in range(3)]
        assert numbers == [1, 2, 3]

    def test_a_version_needs_files(self, harness: Harness) -> None:
        with pytest.raises(InvalidVersionError, match="files"):
            harness.registry.register(replace(sample_new_version(), files=()))

    def test_a_failed_run_is_registered_by_hand_and_marked(self, harness: Harness) -> None:
        failed = replace(sample_new_version("run-1"), origin=VersionOrigin.FAILED_RUN)
        with pytest.raises(InvalidVersionError, match="note"):
            harness.registry.register(failed)
        version = harness.registry.register(replace(failed, note="The disk was full at step 90."))
        assert version.origin is VersionOrigin.FAILED_RUN
        assert version.note == "The disk was full at step 90."

    # get and list

    def test_an_unknown_version_says_what_to_do(self, harness: Harness) -> None:
        with pytest.raises(VersionNotFoundError, match="nope") as error:
            harness.registry.get("nope")
        assert error.value.code == "registry.version_not_found"
        assert error.value.next_step
        assert isinstance(error.value, RegistryError)

    def test_a_version_is_found_by_its_run(self, harness: Harness) -> None:
        version = harness.add("run-1")
        assert harness.registry.find_by_run("run-1") == harness.registry.get(version.id)
        assert harness.registry.find_by_run("run-2") is None

    def test_the_list_is_paged_newest_first(self, harness: Harness) -> None:
        for n in range(5):
            harness.add(f"run-{n}")
        first = harness.registry.list_versions(SAMPLE_LINE_ID, limit=2)
        second = harness.registry.list_versions(SAMPLE_LINE_ID, limit=3, cursor=first.next_cursor)
        assert [v.number for v in (*first.items, *second.items)] == [5, 4, 3, 2, 1]
        assert second.next_cursor is None
        with pytest.raises(InvalidCursorError):
            harness.registry.list_versions(SAMPLE_LINE_ID, cursor="not a cursor")

    def test_the_list_can_show_some_states_only(self, harness: Harness) -> None:
        live = harness.bring_to("run-1", S.LIVE)
        harness.add("run-2")
        shown = harness.registry.list_versions(SAMPLE_LINE_ID, statuses=(S.LIVE,))
        assert [v.id for v in shown.items] == [live.id]

    def test_a_score_is_replaced_by_the_same_evaluation(self, harness: Harness) -> None:
        version = harness.add("run-1")
        score = _score()
        harness.registry.add_scores(version.id, [score])
        after = harness.registry.add_scores(
            version.id, [replace(score, value=0.9), replace(score, slice_name="Fire")]
        )
        assert sorted((s.slice_name or "", s.value) for s in after.scores) == [
            ("", 0.9),
            ("Fire", 0.8),
        ]

    # set_status

    @pytest.mark.parametrize("after", S)
    @pytest.mark.parametrize("before", S)
    def test_every_change_of_state(
        self, harness: Harness, before: VersionStatus, after: VersionStatus
    ) -> None:
        version = harness.bring_to("run-1", before)
        share = 25 if after is S.CANARY else None
        new_share = before is S.CANARY and after is S.CANARY
        if after in ALLOWED_CHANGES[before] or new_share:
            change = harness.move(version.id, after, traffic_percent=share)
            assert (change.before, change.after) == (before, after)
            now = harness.registry.get(version.id)
            assert now.status is after
            assert now.revision > version.revision
            assert now.traffic_percent == {S.LIVE: 100, S.CANARY: 25}.get(after, 0)
        else:
            with pytest.raises(StatusChangeRefusedError) as error:
                harness.move(version.id, after, traffic_percent=share)
            assert error.value.detail
            assert error.value.next_step
            assert harness.registry.get(version.id) == version

    def test_a_live_version_is_not_retired_while_it_takes_traffic(self, harness: Harness) -> None:
        version = harness.bring_to("run-1", S.LIVE)
        with pytest.raises(StatusChangeRefusedError, match="takes traffic") as error:
            harness.move(version.id, S.RETIRED)
        assert "Move its traffic" in error.value.next_step

    def test_a_change_needs_a_reason(self, harness: Harness) -> None:
        version = harness.add("run-1")
        with pytest.raises(StatusChangeRefusedError, match="reason"):
            harness.registry.set_status(version.id, S.RETIRED, actor=DANA, reason="  ")

    def test_a_new_live_version_makes_the_old_one_the_rollback_target(
        self, harness: Harness
    ) -> None:
        old = harness.bring_to("run-1", S.LIVE)
        new = harness.add("run-2")
        with pytest.raises(StatusConflictError, match="v1"):
            harness.move(new.id, S.LIVE)
        harness.move(new.id, S.LIVE, replaces=old.id)
        registry = harness.registry
        live, target = registry.live(SAMPLE_LINE_ID), registry.rollback_target(SAMPLE_LINE_ID)
        assert live is not None and target is not None
        assert (live.id, live.traffic_percent) == (new.id, 100)
        assert (target.id, target.traffic_percent) == (old.id, 0)

    def test_after_a_step_back_nobody_returns_to_the_bad_version_by_accident(
        self, harness: Harness
    ) -> None:
        good = harness.bring_to("run-1", S.LIVE)
        bad = harness.add("run-2")
        harness.move(bad.id, S.LIVE, replaces=good.id)
        harness.move(good.id, S.LIVE, replaces=bad.id)
        live = harness.registry.live(SAMPLE_LINE_ID)
        assert live is not None and live.id == good.id
        assert harness.registry.get(bad.id).status is S.CANDIDATE
        assert harness.registry.rollback_target(SAMPLE_LINE_ID) is None

    def test_the_shares_of_canary_and_live_make_100(self, harness: Harness) -> None:
        live = harness.bring_to("run-1", S.LIVE)
        canary = harness.add("run-2")
        for share in (10, 50):
            harness.move(canary.id, S.CANARY, traffic_percent=share)
            assert harness.registry.get(canary.id).traffic_percent == share
            assert harness.registry.get(live.id).traffic_percent == 100 - share
        harness.move(canary.id, S.CANDIDATE)
        assert harness.registry.get(live.id).traffic_percent == 100

    @pytest.mark.parametrize("share", [None, 0, 100, -5])
    def test_a_canary_needs_a_part_of_the_traffic(
        self, harness: Harness, share: int | None
    ) -> None:
        version = harness.add("run-1")
        with pytest.raises(StatusChangeRefusedError, match="1 to 99"):
            harness.move(version.id, S.CANARY, traffic_percent=share)

    def test_a_line_has_one_canary(self, harness: Harness) -> None:
        harness.bring_to("run-1", S.CANARY)
        other = harness.add("run-2")
        with pytest.raises(StatusConflictError, match="v1"):
            harness.move(other.id, S.CANARY, traffic_percent=10)

    def test_a_change_after_somebody_elses_change_is_a_conflict(self, harness: Harness) -> None:
        version = harness.add("run-1")
        harness.move(version.id, S.RETIRED, expected_revision=version.revision)
        with pytest.raises(StatusConflictError, match="retired"):
            harness.move(version.id, S.LIVE, expected_revision=version.revision)

    def test_of_two_changes_at_once_one_wins(self, harness: Harness) -> None:
        versions = [harness.add(f"run-{n}") for n in range(6)]

        def go_live(n: int) -> str:
            try:
                harness.move(versions[n].id, S.LIVE)
            except StatusConflictError as error:
                assert "live" in error.detail
                return "refused"
            return "live"

        assert sorted(_at_once(6, go_live)) == ["live"] + ["refused"] * 5
        shown = harness.registry.list_versions(SAMPLE_LINE_ID, statuses=(S.LIVE,))
        assert len(shown.items) == 1

    def test_a_build_has_what_its_original_has(self, harness: Harness) -> None:
        original = harness.add("run-1")
        registry, build = harness.registry, sample_build(original)
        made = registry.register(build)
        assert (made.origin, made.number) == (VersionOrigin.BUILD, original.number + 1)
        assert registry.register(build).id == made.id
        assert trained_version(made, registry.get).run_id == "run-1"
        assert trained_version(original, registry.get) == original
        assert not registry.can_serve(made.id).allowed, "it needs a release of its own"
        for wrong in (
            replace(build, run_id="other", parent_version_id=None),
            replace(build, run_id="other", datasets=()),
            replace(build, run_id="other", files=original.files[:1]),
            replace(build, run_id="other", base=replace(original.base, revision="b" * 40)),
        ):
            with pytest.raises(InvalidVersionError):
                registry.register(wrong)

    # can_serve

    @pytest.mark.parametrize("status", [S.SHADOW, S.CANARY, S.LIVE])
    def test_a_version_without_a_release_never_serves(
        self, harness: Harness, status: VersionStatus
    ) -> None:
        version = harness.add("run-1", released=False)
        check = harness.registry.can_serve(version.id)
        assert not check.allowed
        assert check.reasons and check.next_step
        with pytest.raises(NotReleasedError):
            harness.move(version.id, status, traffic_percent=10 if status is S.CANARY else None)

    def test_a_release_that_ended_stops_a_live_version(self, harness: Harness) -> None:
        version = harness.bring_to("run-1", S.LIVE)
        assert harness.registry.can_serve(version.id).allowed
        harness.disallow(version.id)
        assert not harness.registry.can_serve(version.id).allowed

    def test_a_version_that_goes_back_to_candidate_loses_its_release(
        self, harness: Harness
    ) -> None:
        version = harness.bring_to("run-1", S.CANARY)
        harness.move(version.id, S.CANDIDATE)
        assert not harness.registry.can_serve(version.id).allowed
        with pytest.raises(NotReleasedError):
            harness.move(version.id, S.LIVE)

    def test_a_version_does_not_open_for_people_who_may_not_see_its_documents(
        self, harness: Harness
    ) -> None:
        version, registry = harness.add("run-1"), harness.registry
        assert registry.check_audience(version.id).allowed
        harness.open_to(version.id, True)
        check = registry.can_serve(version.id)
        assert not check.allowed and check.next_step
        assert check.reasons == registry.check_audience(version.id).reasons != ()
        for status in (S.SHADOW, S.CANARY, S.LIVE):
            with pytest.raises(AudienceNotAllowedError):
                harness.move(version.id, status, traffic_percent=10 if status is S.CANARY else None)
        base = version.base.digest
        with pytest.raises(AudienceNotAllowedError):
            registry.check_load(version.id, LoadPurpose.PRODUCTION, base_digest=base)
        registry.check_load(version.id, LoadPurpose.EVALUATION, base_digest=base)
        harness.open_to(version.id, False)
        assert registry.can_serve(version.id).allowed
        harness.move(version.id, S.LIVE)

    def test_a_version_that_answers_already_stays_when_fewer_people_may_see_its_documents(
        self, harness: Harness
    ) -> None:
        first = harness.bring_to("run-1", S.LIVE)
        second = harness.add("run-2")
        harness.move(second.id, S.CANARY, traffic_percent=10)
        harness.open_to(first.id, True)
        harness.open_to(second.id, True)
        registry = harness.registry
        for version in (first, second):
            assert not registry.check_audience(version.id).allowed
            assert registry.can_serve(version.id).allowed, "a person decides, not the app"
        harness.move(second.id, S.LIVE, replaces=first.id)
        assert registry.can_serve(first.id).allowed, "the way back stays open"

    def test_a_damaged_version_is_never_served(self, harness: Harness) -> None:
        version = harness.add("run-1")
        harness.damage(version.id)
        damaged = harness.registry.get(version.id)
        assert damaged.health is Health.DAMAGED
        assert damaged.health_reason
        assert not harness.registry.can_serve(version.id).allowed
        with pytest.raises(VersionDamagedError):
            harness.move(version.id, S.LIVE)

    def test_a_version_that_is_held_back_answers_nobody(self, harness: Harness) -> None:
        version = harness.bring_to("run-1", S.LIVE)
        registry = harness.registry
        held = registry.hold_back(version.id, reason="Half of its answers fail.", actor=DANA)
        assert held.held is not None
        assert (held.held.reason, held.held.by) == ("Half of its answers fail.", DANA)
        assert held.status is S.LIVE, "the state of the traffic is for serving to change"
        again = registry.hold_back(version.id, reason="Another reason.", actor=DANA)
        assert again.held == held.held, "the first reason stays"
        check = registry.can_serve(version.id)
        assert not check.allowed and check.next_step
        assert "Half of its answers fail." in " ".join(check.reasons)
        with pytest.raises(NotReleasedError):
            registry.check_load(version.id, LoadPurpose.PRODUCTION, base_digest=version.base.digest)
        free = registry.let_answer(version.id, reason="It was the network.", actor=DANA)
        assert free.held is None
        assert registry.can_serve(version.id).allowed, "its release was never touched"

    def test_a_hold_needs_a_reason(self, harness: Harness) -> None:
        version = harness.bring_to("run-1", S.LIVE)
        with pytest.raises(StatusChangeRefusedError):
            harness.registry.hold_back(version.id, reason=" ")
        harness.registry.hold_back(version.id, reason="Slow.")
        with pytest.raises(StatusChangeRefusedError):
            harness.registry.let_answer(version.id, reason="")
        assert harness.registry.get(version.id).held is not None

    def test_nobody_goes_back_to_a_version_that_is_held_back(self, harness: Harness) -> None:
        first = harness.bring_to("run-1", S.LIVE)
        second = harness.add("run-2")
        harness.registry.hold_back(first.id, reason="Wrong answers.")
        harness.move(second.id, S.LIVE, replaces=first.id)
        assert harness.registry.rollback_target(SAMPLE_LINE_ID) is None
        with pytest.raises(NotReleasedError):
            harness.move(first.id, S.LIVE, replaces=second.id)

    def test_a_damaged_version_is_no_rollback_target(self, harness: Harness) -> None:
        first = harness.bring_to("run-1", S.LIVE)
        second = harness.add("run-2")
        third = harness.add("run-3")
        harness.move(second.id, S.LIVE, replaces=first.id)
        harness.move(third.id, S.LIVE, replaces=second.id)
        harness.damage(second.id)
        target = harness.registry.rollback_target(SAMPLE_LINE_ID)
        assert target is not None and target.id == first.id

    def test_deleting_the_files_leaves_the_record(self, harness: Harness) -> None:
        version = harness.add("run-1")
        gone = harness.registry.delete_files(version.id, reason="Trained on a withdrawn file.")
        assert gone.health is Health.DELETED
        assert (gone.health_reason, gone.files) == ("Trained on a withdrawn file.", version.files)
        assert harness.registry.check_files(version.id).health is Health.DELETED
        check = harness.registry.can_serve(version.id)
        assert not check.allowed
        assert "The files of v1 were deleted: Trained on a withdrawn file." in check.reasons
        with pytest.raises(FilesDeletedError):
            harness.registry.check_load(
                version.id, LoadPurpose.CHAT, base_digest=version.base.digest
            )
        with pytest.raises(VersionDamagedError):
            harness.move(version.id, S.LIVE)
        again = harness.registry.delete_files(version.id, reason="Another reason.")
        assert again == gone, "a second call goes on, and the first reason stays"

    @pytest.mark.parametrize("status", [S.SHADOW, S.CANARY, S.LIVE, S.ROLLBACK_TARGET])
    def test_files_in_use_go_only_when_a_person_has_decided_it(
        self, harness: Harness, status: VersionStatus
    ) -> None:
        version = harness.bring_to("run-1", status)
        with pytest.raises(VersionInUseError):
            harness.registry.delete_files(version.id, reason="Old.")
        assert harness.registry.get(version.id).health is Health.OK
        gone = harness.registry.delete_files(
            version.id, reason="The customer wants it.", actor=DANA, although_in_use=True
        )
        assert gone.health is Health.DELETED
        assert gone.held is not None and gone.held.by == DANA, "it gets no more requests"

    def test_files_are_not_deleted_without_a_reason(self, harness: Harness) -> None:
        version = harness.add("run-1")
        with pytest.raises(StatusChangeRefusedError):
            harness.registry.delete_files(version.id, reason=" ")
        assert harness.registry.get(version.id).health is Health.OK


class LoadSuite:
    def test_production_needs_a_release(self, harness: Harness) -> None:
        version = harness.add("run-1", released=False)
        with pytest.raises(NotReleasedError):
            harness.registry.check_load(
                version.id, LoadPurpose.PRODUCTION, base_digest=version.base.digest
            )

    @pytest.mark.parametrize("purpose", [LoadPurpose.CHAT, LoadPurpose.EVALUATION])
    def test_a_candidate_can_be_loaded_for_a_test(
        self, harness: Harness, purpose: LoadPurpose
    ) -> None:
        version = harness.add("run-1", released=False)
        permit = harness.registry.check_load(version.id, purpose, base_digest=version.base.digest)
        assert permit.purpose is purpose
        assert permit.base == version.base
        assert {f.role for f in permit.files} >= {FileRole.ADAPTER}

    @pytest.mark.parametrize("base_digest", [None, sample_digest("another base")])
    @pytest.mark.parametrize("purpose", LoadPurpose)
    def test_another_base_model_is_refused(
        self, harness: Harness, purpose: LoadPurpose, base_digest: str | None
    ) -> None:
        version = harness.add("run-1")
        with pytest.raises(BaseModelMismatchError, match="trained on"):
            harness.registry.check_load(version.id, purpose, base_digest=base_digest)

    @pytest.mark.parametrize("purpose", LoadPurpose)
    def test_a_damaged_version_is_never_loaded(
        self, harness: Harness, purpose: LoadPurpose
    ) -> None:
        version = harness.add("run-1")
        harness.damage(version.id)
        with pytest.raises(VersionDamagedError):
            harness.registry.check_load(version.id, purpose, base_digest=version.base.digest)


class TraceSuite:
    def test_a_version_leads_back_to_its_run_base_and_data(self, harness: Harness) -> None:
        version = harness.add("run-1")
        trace = harness.registry.trace(version.id, Direction.BACKWARD)
        assert trace.root.kind is NodeKind.VERSION
        assert {n.kind for n in trace.nodes} >= {
            NodeKind.RUN,
            NodeKind.BASE_MODEL,
            NodeKind.DATASET_VERSION,
        }
        nodes, cursor = len(trace.nodes), trace.next_cursor
        while cursor is not None:
            page = harness.registry.trace(version.id, Direction.BACKWARD, cursor=cursor)
            nodes, cursor = nodes + len(page.nodes), page.next_cursor
        assert sum(g.count for g in trace.groups) == nodes

    def test_a_dataset_leads_forward_to_every_version(self, harness: Harness) -> None:
        versions = {harness.add(f"run-{n}").id for n in range(3)}
        trace = harness.registry.trace(
            SAMPLE_DATASET_VERSION_ID, Direction.FORWARD, only=(NodeKind.VERSION,)
        )
        assert {n.id for n in trace.nodes} == versions

    def test_a_version_made_from_another_one_continues_its_trace(self, harness: Harness) -> None:
        parent = harness.add("run-1")
        child = harness.registry.register(
            replace(sample_new_version("run-2"), parent_version_id=parent.id)
        )
        back = harness.registry.trace(child.id, Direction.BACKWARD, only=(NodeKind.VERSION,))
        assert [n.id for n in back.nodes] == [parent.id]
        forward = harness.registry.trace(parent.id, Direction.FORWARD, only=(NodeKind.VERSION,))
        assert [n.id for n in forward.nodes] == [child.id]

    def test_an_unknown_object_has_no_trace(self, harness: Harness) -> None:
        with pytest.raises(TraceNotFoundError, match="nope"):
            harness.registry.trace("nope", Direction.FORWARD)


class RegistryContractSuite(VersionsSuite, LoadSuite, TraceSuite):
    def test_satisfies_the_interface(self, harness: Harness) -> None:
        assert isinstance(harness.registry, Registry)


def _score() -> Score:
    return Score(
        evaluation_id="evaluation-1",
        test_set_version_id="tests-1",
        against=ScoreAgainst.SOURCE_TRUTH,
        value=0.8,
        low=0.75,
        high=0.85,
        cases=500,
        measured_at=SAMPLE_START,
    )


def _at_once(count: int, call: Callable[[int], str]) -> list[str]:
    """Runs ``call`` in ``count`` threads that start together."""
    barrier = threading.Barrier(count)
    results: list[str] = []

    def work(n: int) -> None:
        barrier.wait()
        results.append(call(n))

    threads = [threading.Thread(target=work, args=(n,)) for n in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(results) == count, "a thread ended with an error"
    return results

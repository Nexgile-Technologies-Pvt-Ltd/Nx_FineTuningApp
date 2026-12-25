"""REG-6: every release has one signed evidence pack, and there is no release without it."""

from __future__ import annotations

import base64
import csv
import json
import zipfile
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from html import unescape
from io import BytesIO
from pathlib import Path

import pytest
from sqlalchemy import func, select

from nx_engine.contracts.datasets import VersionNotFoundError
from nx_engine.contracts.distill import DistilOverride, DistilTestOutcome
from nx_engine.contracts.evaluation import GateStatus, RuleStatus, Subject
from nx_engine.contracts.fit import Override, OverrideReason, Verdict
from nx_engine.contracts.registry import (
    GateDecision,
    GateKind,
    GateOverride,
    InvalidVersionError,
    Method,
    SecretStoreLockedError,
    TeacherRef,
    Version,
    VersionStatus,
)
from nx_engine.contracts.security import AuditUnavailableError, SecretStoreState
from nx_engine.core.registry import ModuleNotAvailableError
from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID
from nx_engine.fakes.evaluation import CLAIMS_TEST_SET_ID
from nx_engine.fakes.registry import SAMPLE_PROJECT_ID, sample_new_version
from nx_engine.modules.registry import crypto
from nx_engine.modules.registry.cards import CardKind, CardTexts
from nx_engine.modules.registry.models import DecisionRow, PackRow
from nx_engine.modules.registry.packs import (
    CHECK_PAGE,
    MAX_CHARTS,
    EvidenceState,
    NewChart,
    Pack,
    PackDamagedError,
    PackNotFoundError,
    check_archive,
)
from nx_engine.modules.registry.signing import SigningKeyMissingError

from .gate_suite import Clock
from .support import World

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 20
SAMPLE_PACK = Path(__file__).with_name("sample-evidence.zip.txt")
"""The pack of ``new_version`` below, with made-up data, in base64. The test of the check page in the desktop
app reads it too."""


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def world(tmp_path: Path, clock: Clock) -> World:
    return World(tmp_path / "nx.db", clock=clock)


@pytest.fixture
def version(world: World) -> Version:
    """It passed its tests, and nobody has released it."""
    return new_version(world, "run-1")


def new_version(
    world: World, run_id: str, cost: int = 2_000_000, method: Method = Method.SFT_LORA
) -> Version:
    """Every part of its evidence can be read."""
    new = sample_new_version(run_id)
    teacher = TeacherRef(model_id=OPEN_TEACHER_ID, name="SAMPLE open teacher", terms_version="1")
    base = replace(new.base, model_id=OPEN_STUDENT_ID)
    version = world.service.register(replace(new, base=base, teachers=(teacher,), method=method))
    subject = Subject.version(version.id, label=version.name)
    run = world.evaluation.run(CLAIMS_TEST_SET_ID, subject, include_blind=True)
    costs = replace(run.performance, cost_per_1000_cases_micros=cost, currency="USD")
    world.evaluation.runs[run.id] = replace(run, performance=costs)
    gate = world.evaluation.set_gate(version.id, GateStatus.PASSED)
    world.evaluation.gates[version.id] = replace(gate, run_id=run.id)
    return version


def release(world: World, version: Version, override: GateOverride | None = None) -> GateDecision:
    gate = world.service.ask_release(version.id)
    decision = world.service.gates.decide(
        gate.id,
        seen=gate.request.digest,
        approve=True,
        reason="Better on Spanish claims.",
        override=override,
    )
    assert decision is not None
    return decision


def the_pack(world: World, version: Version) -> Pack:
    [pack] = world.service.packs.list_packs(version.id)
    return pack


def content(world: World, pack: Pack) -> tuple[dict[str, object], str]:
    """The data file and the text of the page."""
    _, data = world.service.packs.read(pack.id)
    with zipfile.ZipFile(BytesIO(data)) as archive:
        assert archive.testzip() is None
        assert archive.namelist() == ["evidence.html", "evidence.json"]
        page = archive.read("evidence.html").decode()
        return json.loads(archive.read("evidence.json")), unescape(page)


def missing(found: dict[str, object]) -> dict[str, str]:
    parts = found["missing"]
    assert isinstance(parts, list)
    return {it["part"]: it["reason"] for it in parts}


def count(world: World, table: type[PackRow | DecisionRow]) -> int:
    with world.database.read_session() as session:
        return session.scalar(select(func.count()).select_from(table)) or 0


# Every release has exactly one pack


def test_a_release_makes_one_signed_pack(world: World, version: Version) -> None:
    decision = release(world, version)

    pack = the_pack(world, version)
    assert (pack.decision_id, pack.state, pack.missing) == (
        decision.id,
        EvidenceState.OK,
        ("The licence of sample/teacher-model (Sample Provider)",),
    )
    found, page = content(world, pack)
    assert found["format"] == "nx.evidence/v1"
    for part in ("tests", "cost", "fit", "lineage", "datasets", "licences", "gates", "risks"):
        assert found[part], part
    assert "Better on Spanish claims." in page
    assert "83.8% to 91.5%" in page, "scores have their interval"
    assert "Version of the rules" in page
    assert "<script" not in page
    assert "registry.evidence_stored" in world.security.audit.actions()
    assert (pack.digest, "registry.evidence_pack", pack.id) in [it[:3] for it in world.files.uses]


def test_an_override_and_its_problems_are_in_the_pack(
    world: World, version: Version, clock: Clock
) -> None:
    world.evaluation.set_gate(version.id, GateStatus.NOT_PASSED)
    ends_at = clock() + timedelta(days=7)
    release(world, version, GateOverride(approver_name="Dana Sample", ends_at=ends_at))

    found, page = content(world, the_pack(world, version))
    decision = found["decision"]
    assert isinstance(decision, dict)
    assert decision["override_by"] == "Dana Sample"
    assert decision["problems"]
    assert "Dana Sample" in page
    assert "Released in spite of a problem" in page


def test_an_overruled_no_that_has_ended_is_still_in_the_pack(
    world: World, version: Version, clock: Clock
) -> None:
    ended = Override(
        id="override-1",
        line_id=version.line_id,
        overrules=Verdict.USE_SMALLER_MODEL,
        approver="Dana Sample",
        kind=OverrideReason.PRIVACY,
        reason="Sample: the text must stay here.",
        created_at=clock() - timedelta(days=60),
        ends_on=(clock() - timedelta(days=30)).date(),
        closed_at=clock() - timedelta(days=40),
        closed_because="The model is trained.",
    )
    world.fit.overrides = lambda line_id: (ended,)  # type: ignore[method-assign]
    release(world, version)
    found, page = content(world, the_pack(world, version))
    assert isinstance(found["fit"], dict)
    assert [it["id"] for it in found["fit"]["overrides"]] == ["override-1"]
    for text in ("Dana Sample", "Sample: the text must stay here.", "The model is trained."):
        assert text in page


def test_who_overruled_the_test_of_a_teacher_is_in_the_pack(
    world: World, version: Version, clock: Clock
) -> None:
    release(world, version)
    assert content(world, the_pack(world, version))[0]["distillation"] is None

    world.distill.overruled = [
        DistilOverride(
            id="override-2",
            line_id=version.line_id,
            run_id="distil-1",
            teacher_id="sample/teacher",
            student_id="sample/student",
            overrules=DistilTestOutcome.GAP_TOO_SMALL,
            approver="Dana Sample",
            kind=OverrideReason.PRIVACY,
            reason="Sample: we want to leave the provider.",
            created_at=clock() - timedelta(days=2),
            ends_on=(clock() + timedelta(days=30)).date(),
        )
    ]
    second = new_version(world, "run-2")
    release(world, second)
    found, page = content(world, the_pack(world, second))
    assert isinstance(found["distillation"], dict)
    assert [it["id"] for it in found["distillation"]["overrides"]] == ["override-2"]
    for text in (
        "Dana Sample",
        "Sample: we want to leave the provider.",
        "The teacher is not better by enough",
        "sample/teacher",
    ):
        assert text in page


@pytest.mark.parametrize(
    ("method", "is_missing"),
    [(Method.SFT_LORA, False), (Method.DISTIL_WRITTEN, True), (Method.DISTIL_ON_POLICY, True)],
)
def test_without_distillation_only_a_distilled_version_lacks_something(
    world: World, method: Method, is_missing: bool
) -> None:
    def switched_off(line_id: str) -> list[DistilOverride]:
        raise ModuleNotAvailableError("distill")

    world.distill.overrides = switched_off  # type: ignore[method-assign]
    version = new_version(world, "run-1", method=method)
    release(world, version)
    missing = content(world, the_pack(world, version))[0]["missing"]
    assert isinstance(missing, list)
    assert ("Test of teacher and student" in [it["part"] for it in missing]) is is_missing


def test_a_rule_with_a_warning_is_a_risk(world: World, version: Version) -> None:
    gate = world.evaluation.gates[version.id]
    rule = replace(
        gate.rules[0], status=RuleStatus.WARNING, title="Speed", detail="Sample: near the limit."
    )
    world.evaluation.gates[version.id] = replace(gate, rules=(rule, *gate.rules[1:]))
    release(world, version)
    found, page = content(world, the_pack(world, version))
    assert {"title": "Warning: Speed", "detail": "Sample: near the limit."} in found["risks"]  # type: ignore[operator]
    assert "<td>Warning</td>" in page


def test_made_up_test_rows_stand_beside_the_test_result(world: World) -> None:
    version = new_version(world, "run-1")
    stored = world.datasets.get_version(version.datasets[0].dataset_version_id)
    why = "Sample: the real cases come in spring."
    world.datasets.get_version = lambda version_id: replace(  # type: ignore[method-assign]
        stored, synthetic_in_test=12, synthetic_in_test_reason=why
    )
    release(world, version)
    found, page = content(world, the_pack(world, version))
    assert isinstance(found["datasets"], list)
    assert [(it["made_up_test_rows"], it["made_up_test_reason"]) for it in found["datasets"]] == [
        (12, why)
    ]
    assert page.count(why) == 2, "beside the test result and under the risks"
    tests = page.split("<h2>Tests</h2>")[1].split("<h2>")[0]
    assert "Made-up rows in the test data" in tests


def test_the_reason_for_the_rules_in_use_is_in_the_pack(world: World, version: Version) -> None:
    why = "Sample: two groups had too few cases."
    gate = world.evaluation.gates[version.id]
    world.evaluation.gates[version.id] = replace(gate, policy_change_reason=why)
    release(world, version)
    assert why in content(world, the_pack(world, version))[1]


def test_the_texts_of_the_model_card_are_signed_with_the_release(
    world: World, version: Version
) -> None:
    texts = CardTexts(purpose="Sample: sorts claims.", risk_class="High")
    world.service.cards.change_texts(CardKind.MODEL, version.id, texts)
    release(world, version)
    found, page = content(world, the_pack(world, version))
    assert found["card"] == {
        "purpose": "Sample: sorts claims.",
        "limits": None,
        "owner": version.owner_name,
        "risk_class": "High",
    }
    assert "Sample: sorts claims." in page
    assert page.count("Not filled in") == 1


def test_a_release_without_a_person_has_a_pack_too(world: World, version: Version) -> None:
    world.service.gates.set_gate(
        SAMPLE_PROJECT_ID, GateKind.PROMOTION, is_on=False, reason="A test project."
    )
    world.service.set_status(version.id, VersionStatus.LIVE, reason="First one.")

    _, page = content(world, the_pack(world, version))
    assert "Nobody decided about this release." in page
    assert "A test project." in page


def test_a_new_release_of_the_same_version_gets_its_own_pack(
    world: World, version: Version
) -> None:
    first = release(world, version)
    world.service.gates.end_decision(first.id, reason="A wrong limit.")
    second = release(world, version)
    packs = world.service.packs.list_packs(version.id)
    assert {it.decision_id for it in packs} == {first.id, second.id}
    assert len(packs) == 2


def test_a_refusal_has_no_pack(world: World, version: Version) -> None:
    gate = world.service.ask_release(version.id)
    world.service.gates.decide(
        gate.id, seen=gate.request.digest, approve=False, reason="Not good enough."
    )
    assert world.service.packs.list_packs(version.id) == ()


def without_a_key(world: World) -> None:
    for info in world.security.secrets.list():
        world.security.secrets.delete(info.name)


def with_a_locked_store(world: World) -> None:
    world.security.secrets.state = SecretStoreState.LOCKED


def with_a_full_disk(world: World) -> None:
    def put(*_args: object, **_kwargs: object) -> str:
        raise OSError(28, "No space left on device")

    world.files.put = put  # type: ignore[method-assign]


def without_the_activity_log(world: World) -> None:
    record = world.security.audit.record

    def fail(action: str, *args: object, **kwargs: object) -> object:
        if action == "registry.evidence_stored":
            raise AuditUnavailableError("The activity log cannot be written.")
        return record(action, *args, **kwargs)  # type: ignore[arg-type]

    world.security.audit.record = fail  # type: ignore[method-assign, assignment]


@pytest.mark.parametrize(
    ("breaks", "error"),
    [
        (without_a_key, SigningKeyMissingError),
        (with_a_locked_store, SecretStoreLockedError),
        (with_a_full_disk, OSError),
        (without_the_activity_log, AuditUnavailableError),
    ],
)
def test_without_a_pack_nothing_is_released(
    world: World, version: Version, breaks: Callable[[World], None], error: type[Exception]
) -> None:
    gate = world.service.ask_release(version.id)
    breaks(world)
    with pytest.raises(error):
        world.service.gates.decide(
            gate.id, seen=gate.request.digest, approve=True, reason="Better."
        )
    assert (count(world, PackRow), count(world, DecisionRow)) == (0, 0)
    assert world.service.get(version.id).status is VersionStatus.CANDIDATE


# The signature


def test_no_byte_of_a_pack_can_change(world: World, version: Version) -> None:
    release(world, version)
    pack, data = world.service.packs.read(the_pack(world, version).id)
    signed = check_archive(data)
    assert signed is not None
    assert (signed.purpose, signed.key_id) == (crypto.EVIDENCE_PACK, pack.key_id)

    steps = [*range(0, len(data), 37), *range(len(data) - 260, len(data))]
    for index in steps:
        changed = bytearray(data)
        changed[index] ^= 1
        assert check_archive(bytes(changed)) is None, index
    assert check_archive(data + b"\0") is None
    assert check_archive(data[:-1]) is None
    assert check_archive(b"") is None


def test_a_pack_that_changed_on_the_disk_is_not_given_out(world: World, version: Version) -> None:
    release(world, version)
    pack = the_pack(world, version)

    data = world.files.content[pack.digest]
    world.files.content[pack.digest] = data[:100] + b"\0" + data[101:]
    assert the_pack(world, version).state is EvidenceState.CHANGED
    with pytest.raises(PackDamagedError, match="was changed"):
        world.service.packs.read(pack.id)

    world.files.lost.add(pack.digest)
    assert the_pack(world, version).state is EvidenceState.MISSING
    with pytest.raises(PackDamagedError, match="not there any more"):
        world.service.packs.read(pack.id)


def test_an_old_pack_is_checked_with_the_key_of_its_time(world: World, version: Version) -> None:
    release(world, version)
    old = the_pack(world, version)
    without_a_key(world)
    new_key = world.service.signer.create_key(reason="The old one was lost.")

    assert new_key.id != old.key_id
    assert the_pack(world, version).state is EvidenceState.OK
    _, data = world.service.packs.read(old.id)
    signed = check_archive(data)
    assert signed is not None and signed.key_id == old.key_id


def test_the_sample_for_the_check_page_is_a_signed_pack() -> None:
    data = base64.b64decode(SAMPLE_PACK.read_text(encoding="ascii"))
    signed = check_archive(data)
    assert signed is not None
    with zipfile.ZipFile(BytesIO(data)) as archive:
        assert "is made up" in archive.read("evidence.html").decode()


def test_the_check_page_needs_no_network() -> None:
    page = CHECK_PAGE.read_text(encoding="utf-8")
    assert "default-src 'none'" in page
    assert "http" not in page.replace("http-equiv", "")


# What it says


def test_it_says_who_built_and_who_approved(world: World, version: Version) -> None:
    release(world, version)
    found, page = content(world, the_pack(world, version))
    decision = found["decision"]
    assert isinstance(decision, dict)
    assert decision["same_person"] is True
    assert "No second person looked at it." in page
    assert "SR 11-7" not in page


def test_the_same_person_as_the_owner_built_and_approved(world: World) -> None:
    new = sample_new_version("run-1")
    version = world.service.register(replace(new, owner_name="Local user"))
    world.allow(version.id)
    _, page = content(world, the_pack(world, version))
    assert "The same person built and approved this version: Local user." in page


def test_it_says_whose_clock_it_was(world: World, version: Version, clock: Clock) -> None:
    clock.at = datetime.fromisoformat("1999-12-31T10:00:00+00:00")
    release(world, version)
    found, page = content(world, the_pack(world, version))
    assert found["made_at"] == "1999-12-31T10:00:00Z"
    assert "All times come from the clock of the computer that made this pack." in page


def test_missing_evidence_is_named(world: World, version: Version) -> None:
    def broken(*_args: object) -> object:
        raise RuntimeError("secret detail")

    def gone(*_args: object) -> object:
        raise VersionNotFoundError("This dataset was deleted.", next_step="Look for it.")

    world.evaluation.gates[version.id] = replace(world.evaluation.gates[version.id], run_id=None)
    world.cost.totals = broken  # type: ignore[method-assign, assignment]
    world.fit.latest_verdict = lambda line_id: None  # type: ignore[method-assign]
    world.datasets.get_version = gone  # type: ignore[method-assign, assignment]
    world.catalogue.licence_chain = broken  # type: ignore[method-assign, assignment]
    release(world, version)

    pack = the_pack(world, version)
    found, page = content(world, pack)
    parts = missing(found)
    assert set(parts) >= {"Scores", "Cost", "Is tuning worth it", "Licences"}
    assert "This dataset was deleted." in parts.values()
    assert pack.missing == tuple(parts)
    assert "secret detail" not in page
    for part, reason in parts.items():
        assert part in page
        assert reason in page
    assert "Nothing. Every part of the evidence could be read." not in page


def test_only_totals_and_ids_are_in_the_pack(world: World, version: Version) -> None:
    """No case, no row, no passage and no name of a document."""
    release(world, version)
    found, page = content(world, the_pack(world, version))
    everything = json.dumps(found, ensure_ascii=False) + page

    texts: set[str] = set()
    for document in world.sources.list_documents().items:
        texts.add(document.name)
    for reference in version.datasets:
        for row in world.datasets.iter_rows(reference.dataset_version_id):
            texts |= {message.content or "" for message in row.messages}
    assert len(texts) > 20
    assert [text for text in texts if text and text in everything] == []


def test_the_cost_is_compared_with_the_live_version(world: World, version: Version) -> None:
    release(world, version)
    world.service.set_status(version.id, VersionStatus.LIVE, reason="First one.")
    second = new_version(world, "run-2", cost=1_000_000)
    release(world, second)
    found, page = content(world, the_pack(world, second))
    cost = found["cost"]
    assert isinstance(cost, dict)
    assert cost["change_percent"] == -50.0
    assert "The answers cost 50% less than those of v1." in page


def test_the_teacher_of_a_dataset_and_its_overlaps_are_named(world: World) -> None:
    version = new_version(world, "run-1")
    [reference] = version.datasets
    stored = world.datasets.get_version(reference.dataset_version_id)
    reason = "Both use the public example of the regulator."
    world.datasets.get_version = lambda version_id: replace(  # type: ignore[method-assign]
        stored, accepted_overlaps=(reason,)
    )
    release(world, version)
    found, page = content(world, the_pack(world, version))
    teachers = found["teachers"]
    assert isinstance(teachers, list)
    assert [it["from_dataset"] for it in teachers] == [
        None,
        f"{stored.dataset_name}, version {stored.number}",
    ]
    assert page.count(reason) == 2, "under the datasets and under the risks"


def test_text_from_outside_stays_text(world: World, version: Version) -> None:
    gate = world.service.ask_release(version.id)
    reason = "<img src=x onerror=alert(1)>"
    world.service.gates.decide(gate.id, seen=gate.request.digest, approve=True, reason=reason)
    _, data = world.service.packs.read(the_pack(world, version).id)
    with zipfile.ZipFile(BytesIO(data)) as archive:
        page = archive.read("evidence.html").decode()
    assert "<img src=x" not in page
    assert "&lt;img src=x" in page


# After the release


def test_a_rollback_adds_a_note_and_leaves_the_pack(world: World, version: Version) -> None:
    release(world, version)
    world.service.set_status(version.id, VersionStatus.LIVE, reason="First one.")
    before = world.service.packs.read(the_pack(world, version).id)[1]
    second = new_version(world, "run-2")
    release(world, second)
    world.service.set_status(
        second.id, VersionStatus.LIVE, replaces=version.id, reason="Better in tests."
    )
    pack = the_pack(world, second)
    kept = world.service.packs.read(pack.id)[1]

    world.service.set_status(
        version.id, VersionStatus.LIVE, replaces=second.id, reason="v2 gave a wrong limit."
    )

    after = the_pack(world, second)
    assert after.state is EvidenceState.OK
    assert world.service.packs.read(pack.id)[1] == kept
    assert "v2 gave a wrong limit." in after.notes[-1].reason
    assert "The release ended." in after.notes[-1].what
    assert world.service.packs.read(the_pack(world, version).id)[1] == before

    name, data = world.service.packs.notes_file(pack.id)
    assert name.startswith("notes-") and name.endswith(".zip")
    signed = check_archive(data)
    assert signed is not None and signed.purpose == crypto.EVIDENCE_NOTES
    with zipfile.ZipFile(BytesIO(data)) as archive:
        notes = json.loads(archive.read("notes.json"))
        assert "v2 gave a wrong limit." in archive.read("notes.html").decode()
    assert (notes["pack_id"], notes["pack_sha256"]) == (pack.id, pack.digest)
    assert len(notes["notes"]) == len(after.notes)


def test_without_anything_new_there_are_no_notes(world: World, version: Version) -> None:
    release(world, version)
    with pytest.raises(PackNotFoundError, match="no notes"):
        world.service.packs.notes_file(the_pack(world, version).id)
    with pytest.raises(PackNotFoundError):
        world.service.packs.get("nothing")


# Charts


def chart(chart_id: str = "loss", **changes: str) -> NewChart:
    new = NewChart(
        chart_id=chart_id,
        title="Did the training settle?",
        finding="The loss stopped falling after step 40.",
        png_base64=base64.b64encode(PNG).decode(),
        table_csv="# Dataset version: 3\r\nStep,Loss\r\n1,2.1\r\n40,0.4\r\n",
    )
    return replace(new, **changes)


def test_an_attached_chart_is_in_the_next_pack_with_its_table(
    world: World, version: Version
) -> None:
    packs = world.service.packs
    packs.attach(version.id, chart())
    packs.attach(version.id, chart(finding="It settled after step 38."))
    [attached] = packs.charts(version.id)
    release(world, version)
    packs.detach(attached.id)

    assert packs.charts(version.id) == ()
    _, page = content(world, the_pack(world, version))
    assert "It settled after step 38." in page
    assert "after step 40" not in page
    assert "<li>Dataset version: 3</li>" in page
    assert "<td>40</td><td>0.4</td>" in page
    assert base64.b64encode(PNG).decode() in page
    actions = world.security.audit.actions()
    assert actions.count("registry.chart_attached") == 2
    assert actions.count("registry.chart_detached") == 1
    with pytest.raises(PackNotFoundError):
        packs.detach(attached.id)


@pytest.mark.parametrize(
    "changes",
    [
        {"png_base64": "not base64!"},
        {"png_base64": base64.b64encode(b"<svg onload=alert(1)>").decode()},
        {"png_base64": base64.b64encode(PNG + b"\0" * 3 * 1024 * 1024).decode()},
        {"finding": " "},
        {"table_csv": "x" * (1024 * 1024 + 1)},
        {"table_csv": "x" * 200_000},
    ],
)
def test_a_chart_that_cannot_be_kept(
    world: World, version: Version, changes: dict[str, str]
) -> None:
    before = csv.field_size_limit(10**6)  # As other parts of the engine set it.
    try:
        with pytest.raises(InvalidVersionError):
            world.service.packs.attach(version.id, chart(**changes))
    finally:
        csv.field_size_limit(before)
    assert world.service.packs.charts(version.id) == ()


def test_a_full_list_of_charts_still_takes_a_newer_one_of_the_same_kind(
    world: World, version: Version
) -> None:
    for number in range(MAX_CHARTS):
        world.service.packs.attach(version.id, chart(f"chart-{number}"))
    world.service.packs.attach(version.id, chart("chart-3", finding="A newer one."))
    with pytest.raises(InvalidVersionError, match="at most"):
        world.service.packs.attach(version.id, chart("one-more"))
    assert len(world.service.packs.charts(version.id)) == MAX_CHARTS

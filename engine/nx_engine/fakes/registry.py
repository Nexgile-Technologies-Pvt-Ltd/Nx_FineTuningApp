"""A working stand-in for the ``registry`` module, filled with made-up versions.

ALL DATA IN THIS FILE IS MADE UP. The scores are invented and say nothing about any
model. Every label starts with "SAMPLE", so that nobody mistakes it for real output.

    registry = FakeRegistry()                  # the sample versions
    registry = FakeRegistry(samples=False)     # empty, for your own tests

    registry.get(RETIRED_VERSION_ID)           # v1
    registry.get(ROLLBACK_VERSION_ID)          # v2, was live before v3
    registry.get(LIVE_VERSION_ID)              # v3
    registry.get(PASSED_VERSION_ID)            # v4, a candidate that may be released
    registry.get(FAILED_GATE_VERSION_ID)       # v5, a candidate that may not
    registry.get(FAILED_RUN_VERSION_ID)        # v6, the checkpoint of a run that failed
    registry.get(DAMAGED_VERSION_ID)           # v7, one of its files is missing

The rules about states are the real ones. These calls exist only here, to set up a test:

    registry.allow(version_id)                 # as if it had passed the promotion gate
    registry.disallow(version_id, "why")       # as if its override had ended
    registry.damage(version_id, "why")         # as if a file was gone
    registry.link(node, node)                  # adds a link for trace()

The stand-in for the gates has the real rules too, but every gate starts turned off, so that
nothing waits for a decision unless your test wants it:

    gates = FakeGates(on=True)                 # every gate asks
    gates.require(request)                     # raises GateOpenError
    gates.approve_all()                        # as if a person had approved what is open

An export of the stand-in is a real ZIP file, but it has no weights:

    exports = FakeExports(registry)            # brings a version into this registry
"""

from __future__ import annotations

import hashlib
import itertools
import threading
import zipfile
from collections import Counter, deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path

from nx_engine.contracts.registry import (
    DEFAULT_LIMIT,
    EXPORT_FORMAT,
    MAX_LIMIT,
    TAKES_TRAFFIC,
    AudienceNotAllowedError,
    BaseModel,
    BaseModelMismatchError,
    DatasetRef,
    DatasetRole,
    Direction,
    Export,
    ExportChoice,
    ExportList,
    ExportNotFoundError,
    ExportPart,
    ExportWanted,
    FileKind,
    FileRole,
    Gate,
    GateApproval,
    GateChangedError,
    GateCheck,
    GateClosedError,
    GateDecision,
    GateKind,
    GateNotFoundError,
    GateOpenError,
    GateOverride,
    GateOwner,
    GatePage,
    GateRefusedError,
    GateRequest,
    GateSetting,
    GateState,
    GateSubject,
    Health,
    Hold,
    Imported,
    InvalidCursorError,
    InvalidVersionError,
    LinkReport,
    ListedBase,
    ListedDataset,
    ListedFile,
    ListedLicence,
    ListedVersion,
    LoadPermit,
    LoadPurpose,
    Method,
    NewVersion,
    NodeKind,
    NotAnExportError,
    NotInExport,
    NotReleasedError,
    ReceivedDataset,
    ReceivedExport,
    RunAlreadyRegisteredError,
    Score,
    ScoreAgainst,
    ServeCheck,
    SignedBy,
    StatusChange,
    StatusChangeRefusedError,
    StatusConflictError,
    TeacherRef,
    Trace,
    TraceEdge,
    TraceGap,
    TraceGroup,
    TraceNode,
    TraceNotFoundError,
    Version,
    VersionFile,
    VersionInUseError,
    VersionNotFoundError,
    VersionOrigin,
    VersionPage,
    VersionStatus,
    check_answer,
    check_approvals_needed,
    check_build,
    explain_hold,
    explain_refusal,
    why_not,
    why_unusable,
)
from nx_engine.contracts.security import LOCAL_USER, THE_APP, Actor, OwnWorkError

IS_FAKE = True

#: The project and the line are the ones in ``nx_engine.fakes.projects``.
SAMPLE_PROJECT_ID = "01900000-0000-7000-8000-000000000001"
SAMPLE_LINE_ID = "01900000-0000-7000-8000-000000000011"

RETIRED_VERSION_ID = "01900000-0000-7000-8000-000000001701"
ROLLBACK_VERSION_ID = "01900000-0000-7000-8000-000000001702"
LIVE_VERSION_ID = "01900000-0000-7000-8000-000000001703"
DAMAGED_VERSION_ID = "01900000-0000-7000-8000-000000001707"
#: The next three have the same IDs in ``nx_engine.fakes.evaluation``.
PASSED_VERSION_ID = "01900000-0000-7000-8000-000000001611"
FAILED_GATE_VERSION_ID = "01900000-0000-7000-8000-000000001612"
FAILED_RUN_VERSION_ID = "01900000-0000-7000-8000-000000001614"

#: The dataset, documents, passages and rows are the ones in ``nx_engine.fakes.datasets``.
SAMPLE_DATASET_VERSION_ID = "01900000-0000-7000-8000-000000000101"
SAMPLE_DOCUMENT_ID = "01900000-0000-7000-8001-000000000001"
SAMPLE_DELETED_DOCUMENT_ID = "01900000-0000-7000-8001-000000000002"
#: Exists only here. It was imported without its sources.
SAMPLE_IMPORTED_DATASET_VERSION_ID = "01900000-0000-7000-8000-000000001709"

SAMPLE_START = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
_NOT_RELEASED = "This version has not passed the promotion gate."
_HAS_ANSWERED = TAKES_TRAFFIC | {VersionStatus.ROLLBACK_TARGET}


def sample_digest(text: str) -> str:
    """A digest for a file that does not exist."""
    return hashlib.sha256(f"SAMPLE {text}".encode()).hexdigest()


def sample_base() -> BaseModel:
    return BaseModel(
        model_id="sample-base-model",
        name="SAMPLE base model 8B",
        revision="0" * 40,
        digest=sample_digest("base weights"),
        licence="Apache-2.0",
    )


def sample_new_version(run_id: str = "sample-run", line_id: str = SAMPLE_LINE_ID) -> NewVersion:
    """Something to register in a test."""
    return NewVersion(
        line_id=line_id,
        run_id=run_id,
        base=sample_base(),
        method=Method.SFT_QLORA,
        datasets=(
            DatasetRef(
                dataset_version_id=SAMPLE_DATASET_VERSION_ID,
                digest=sample_digest("dataset"),
            ),
        ),
        files=(
            VersionFile(
                name="adapter_model.safetensors",
                digest=sample_digest(f"adapter of {run_id}"),
                size_bytes=1_000_000,
                role=FileRole.ADAPTER,
            ),
            VersionFile(
                name="adapter_config.json",
                digest=sample_digest("adapter config"),
                size_bytes=800,
                role=FileRole.ADAPTER_CONFIG,
            ),
        ),
        owner_name="Sample Owner",
        teachers=(TeacherRef(model_id="sample-teacher", name="SAMPLE open teacher"),),
        settings={"rank": 16, "learning_rate": 0.0002, "seed": 7},
        precision="4bit",
        trained_at=SAMPLE_START,
    )


def sample_build(original: Version, bits: int = 4) -> NewVersion:
    """A build of this version with fewer bits, as `serving` registers it."""
    return NewVersion(
        line_id=original.line_id,
        run_id=f"{original.id}-llama-cpp-{bits}",
        origin=VersionOrigin.BUILD,
        parent_version_id=original.id,
        base=original.base,
        method=original.method,
        datasets=original.datasets,
        teachers=original.teachers,
        files=original.files,
        owner_name=original.owner_name,
        settings={**original.settings, "build_bits": bits},
        precision=original.precision,
        trained_at=original.trained_at,
    )


_LIST = "export.json"
_SAMPLE_GUIDE = b"SAMPLE. This export is made up.\n"
_SAMPLE_DATASET = ListedDataset(
    version_id=SAMPLE_DATASET_VERSION_ID,
    name="SAMPLE dataset",
    number=1,
    role=DatasetRole.TRAINING,
    digest=sample_digest("dataset"),
    row_count=3,
    folder=None,
)
_SAMPLE_LICENCE = ListedLicence(
    applies_to="SAMPLE open student",
    name="Apache-2.0",
    version="2.0",
    url="https://www.apache.org/licenses/LICENSE-2.0",
    read_on=SAMPLE_START.date(),
    summary="SAMPLE",
    conditions=[],
)


class FakeRegistry:
    """Keeps the promises of ``nx_engine.contracts.registry.Registry``, in memory."""

    is_fake = True

    def __init__(self, *, samples: bool = True) -> None:
        self.versions: dict[str, Version] = {}
        self.changes: list[StatusChange] = []
        self._new: dict[str, NewVersion] = {}
        self._allowed: set[str] = set()
        self._refusals: dict[str, str] = {}
        self._too_wide: dict[str, str] = {}
        self._nodes: dict[tuple[NodeKind, str], TraceNode] = {}
        self._edges: list[TraceEdge] = []
        self._gaps: dict[tuple[NodeKind, str], TraceGap] = {}
        self._ids = itertools.count(1)
        self._lock = threading.RLock()
        self.releases = FakeGates(on=True)
        """The questions of `ask_release`."""
        if samples:
            self._add_samples()

    # Only here, to set up a test

    def allow(self, version_id: str) -> None:
        self._allowed.add(self.get(version_id).id)
        self._refusals.pop(version_id, None)

    def disallow(self, version_id: str, reason: str = _NOT_RELEASED) -> None:
        self._allowed.discard(self.get(version_id).id)
        self._refusals[version_id] = reason

    def open_to_too_many(self, version_id: str, reason: str | None) -> None:
        """Somebody who can ask the model may not see all that it learned from. None ends that."""
        self._too_wide.pop(self.get(version_id).id, None)
        if reason is not None:
            self._too_wide[version_id] = reason

    def damage(self, version_id: str, reason: str) -> None:
        self._update(version_id, health=Health.DAMAGED, health_reason=reason)

    def link(self, source: TraceNode, target: TraceNode) -> None:
        for node in (source, target):
            self._nodes.setdefault((node.kind, node.id), node)
        self._edges.append(
            TraceEdge(
                source_kind=source.kind,
                source_id=source.id,
                target_kind=target.kind,
                target_id=target.id,
            )
        )

    # The contract

    def register(self, new: NewVersion) -> Version:
        with self._lock:
            known = self.find_by_run(new.run_id)
            if known is not None:
                if _content(self._new[new.run_id]) == _content(new):
                    return known
                raise RunAlreadyRegisteredError(
                    f"The run {new.run_id} is already registered as {known.name}, "
                    "with different content."
                )
            if not new.files:
                raise InvalidVersionError("The field “files” is empty. A version needs its files.")
            if new.origin is VersionOrigin.FAILED_RUN and not (new.note or "").strip():
                raise InvalidVersionError(
                    "The field “note” is empty. Say why the checkpoint of a failed run is "
                    "worth keeping."
                )
            if new.origin is VersionOrigin.BUILD:
                original = new.parent_version_id and self.get(new.parent_version_id)
                check_build(new, original or None)
            now = datetime.now(UTC)
            version = Version(
                id=f"01900000-0000-7000-8017-{next(self._ids):012d}",
                line_id=new.line_id,
                project_id=SAMPLE_PROJECT_ID,
                number=1 + sum(v.line_id == new.line_id for v in self.versions.values()),
                run_id=new.run_id,
                origin=new.origin,
                base=new.base,
                method=new.method,
                datasets=tuple(new.datasets),
                teachers=tuple(new.teachers),
                files=tuple(new.files),
                owner_name=new.owner_name,
                status=VersionStatus.CANDIDATE,
                traffic_percent=0,
                revision=1,
                registered_at=now,
                status_changed_at=now,
                parent_version_id=new.parent_version_id,
                settings=dict(new.settings),
                precision=new.precision,
                trained_at=new.trained_at,
                note=new.note,
            )
            self.versions[version.id] = version
            self._new[new.run_id] = new
            self._link_version(version)
            return version

    def get(self, version_id: str) -> Version:
        try:
            return self.versions[version_id]
        except KeyError:
            raise VersionNotFoundError(
                f"There is no model version with the ID {version_id}."
            ) from None

    def find_by_run(self, run_id: str) -> Version | None:
        return next((v for v in self.versions.values() if v.run_id == run_id), None)

    def list_versions(
        self,
        line_id: str,
        *,
        statuses: Sequence[VersionStatus] = (),
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> VersionPage:
        found = sorted(
            (
                v
                for v in self.versions.values()
                if v.line_id == line_id and (not statuses or v.status in statuses)
            ),
            key=lambda v: -v.number,
        )
        start, end = _window(cursor, limit)
        return VersionPage(
            items=tuple(found[start:end]), next_cursor=str(end) if end < len(found) else None
        )

    def live(self, line_id: str) -> Version | None:
        return self._first(line_id, VersionStatus.LIVE)

    def rollback_target(self, line_id: str) -> Version | None:
        found = [
            v
            for v in self.versions.values()
            if v.line_id == line_id
            and v.status is VersionStatus.ROLLBACK_TARGET
            and v.health is Health.OK
            and v.held is None
        ]
        return max(found, key=lambda v: v.status_changed_at, default=None)

    def add_scores(self, version_id: str, scores: Sequence[Score]) -> Version:
        merged = {_score_key(s): s for s in (*self.get(version_id).scores, *scores)}
        return self._update(version_id, scores=tuple(merged.values()))

    def set_status(
        self,
        version_id: str,
        status: VersionStatus,
        *,
        reason: str,
        actor: Actor | None = None,
        traffic_percent: int | None = None,
        replaces: str | None = None,
        expected_revision: int | None = None,
    ) -> StatusChange:
        with self._lock:
            version = self.get(version_id)
            if not reason.strip():
                raise StatusChangeRefusedError(
                    "A change of state needs a reason.", next_step="Write one sentence."
                )
            if expected_revision is not None and expected_revision != version.revision:
                raise StatusConflictError(
                    f"{version.name} was changed in the meantime. It is now in the state "
                    f"“{version.status.value.replace('_', ' ')}”."
                )
            share = self._share(version, status, traffic_percent)
            if status in TAKES_TRAFFIC or status is VersionStatus.SHADOW:
                self._need_files(version)
                self._need_release(version_id)
            return self._change(version, status, share, replaces, actor or LOCAL_USER, reason)

    def hold_back(self, version_id: str, *, reason: str, actor: Actor | None = None) -> Version:
        return self._hold(
            version_id, Hold(since=datetime.now(UTC), reason=reason, by=actor or LOCAL_USER)
        )

    def let_answer(self, version_id: str, *, reason: str, actor: Actor | None = None) -> Version:
        return self._hold(version_id, None, reason)

    def _hold(self, version_id: str, hold: Hold | None, reason: str | None = None) -> Version:
        if not (hold.reason if hold else reason or "").strip():
            raise StatusChangeRefusedError("This needs a reason.", next_step="Write one sentence.")
        with self._lock:
            version = self.get(version_id)
            if (version.held is None) is (hold is None):
                return version
            return self._update(version_id, held=hold)

    def ask_release(self, version_id: str) -> Gate:
        version = self.get(version_id)
        self._need_no_release(version)
        return self.releases.open_gate(_release_of(version))

    def release_by_rule(self, version_id: str, *, allowed_by: Actor, reason: str) -> GateDecision:
        """After `disallow` it refuses, as if the tests of the version did not allow a release."""
        version = self.get(version_id)
        self._need_no_release(version)
        if version_id in self._refusals:
            raise GateRefusedError(
                f"No rule can release this version. {self._refusals[version_id]}",
                next_step="Open the version, look at its tests, and ask for its release there.",
            )
        decision = self.releases.decide_by_rule(
            _release_of(version), allowed_by=allowed_by, reason=reason
        )
        self.allow(version_id)
        return decision

    def _need_no_release(self, version: Version) -> None:
        self._need_files(version)
        if version.id in self._allowed or version.status is VersionStatus.RETIRED:
            raise GateRefusedError(
                f"{version.name} is released already, or it is retired.",
                next_step="Open the version, and look at its state.",
            )

    def can_serve(self, version_id: str) -> ServeCheck:
        version = self.get(version_id)
        reasons = []
        unusable = why_unusable(version.name, version.health, version.health_reason)
        if unusable is not None:
            reasons.append(unusable.detail)
        if version.held is not None:
            reasons.append(explain_hold(version.name, version.held))
        if version_id not in self._allowed:
            reasons.append(self._refusals.get(version_id, _NOT_RELEASED))
        audience = self.check_audience(version_id)
        next_step = NotReleasedError.next_step if reasons else audience.next_step
        if version.status not in _HAS_ANSWERED:
            reasons += audience.reasons
        return ServeCheck(
            version_id=version_id,
            allowed=not reasons,
            reasons=tuple(reasons),
            next_step=next_step if reasons else None,
        )

    def check_audience(self, version_id: str) -> ServeCheck:
        reason = self._too_wide.get(self.get(version_id).id)
        return ServeCheck(
            version_id=version_id,
            allowed=reason is None,
            reasons=() if reason is None else (reason,),
            next_step=None if reason is None else AudienceNotAllowedError.next_step,
        )

    def _need_release(self, version_id: str) -> None:
        check = self.can_serve(version_id)
        if check.allowed:
            return
        if check.reasons == self.check_audience(version_id).reasons:
            raise AudienceNotAllowedError(" ".join(check.reasons))
        raise NotReleasedError(self._refusals.get(version_id, _NOT_RELEASED))

    def _need_files(self, version: Version) -> None:
        unusable = why_unusable(version.name, version.health, version.health_reason)
        if unusable is not None:
            raise unusable

    def check_files(self, version_id: str) -> Version:
        return self.get(version_id)

    def delete_files(
        self,
        version_id: str,
        *,
        reason: str,
        actor: Actor | None = None,
        although_in_use: bool = False,
    ) -> Version:
        if not reason.strip():
            raise StatusChangeRefusedError("This needs a reason.", next_step="Write one sentence.")
        with self._lock:
            version = self.get(version_id)
            in_use = version.status not in (VersionStatus.CANDIDATE, VersionStatus.RETIRED)
            if version.health is Health.DELETED:
                return version
            if in_use and not although_in_use:
                raise VersionInUseError(f"{version.name} is in use.")
            if in_use:
                self.hold_back(version_id, reason=reason, actor=actor)
            return self._update(version_id, health=Health.DELETED, health_reason=reason)

    def check_load(
        self,
        version_id: str,
        purpose: LoadPurpose,
        *,
        base_digest: str | None = None,
    ) -> LoadPermit:
        version = self.get(version_id)
        self._need_files(version)
        if version.is_adapter and base_digest != version.base.digest:
            raise BaseModelMismatchError(
                f"{version.name} was trained on {version.base.name}, revision "
                f"{version.base.revision}. "
                + ("No base model was named." if base_digest is None else "This is another one.")
            )
        if purpose is LoadPurpose.PRODUCTION:
            self._need_release(version_id)
        return LoadPermit(
            version_id=version_id,
            purpose=purpose,
            base=version.base,
            files=version.files,
            signed_by=SignedBy.THIS_WORKSPACE,
            key_id="sample-key",
            checked_at=datetime.now(UTC),
        )

    def trace(
        self,
        id: str,
        direction: Direction,
        *,
        kind: NodeKind | None = None,
        only: Sequence[NodeKind] = (),
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> Trace:
        root = next(
            (n for key, n in self._nodes.items() if n.id == id and kind in (None, key[0])), None
        )
        if root is None:
            raise TraceNotFoundError(f"Nothing in the registry has a link to {id}.")
        reached, edges = self._walk(root, direction)
        shown = [n for n in reached if not only or n.kind in only]
        start, end = _window(cursor, limit)
        seen = {(n.kind, n.id) for n in (root, *shown[:end])}
        counts = Counter(n.kind for n in reached)
        return Trace(
            root=root,
            direction=direction,
            groups=tuple(TraceGroup(kind=k, count=counts[k]) for k in NodeKind if counts[k]),
            nodes=tuple(shown[start:end]),
            edges=tuple(
                e
                for e in edges
                if (e.source_kind, e.source_id) in seen and (e.target_kind, e.target_id) in seen
            ),
            gaps=tuple(
                self._gaps[key]
                for key in ((n.kind, n.id) for n in (root, *reached))
                if key in self._gaps
            ),
            next_cursor=str(end) if end < len(shown) else None,
        )

    def check_links(self) -> LinkReport:
        return LinkReport(
            checked_at=SAMPLE_START,
            versions=len(self.versions),
            datasets=sum(kind is NodeKind.DATASET_VERSION for kind, _ in self._nodes),
            documents=sum(kind is NodeKind.DOCUMENT for kind, _ in self._nodes),
            gaps=tuple(self._gaps.values()),
        )

    # Inside

    def _first(self, line_id: str, status: VersionStatus) -> Version | None:
        return next(
            (v for v in self.versions.values() if v.line_id == line_id and v.status is status),
            None,
        )

    def _update(self, version_id: str, **changes: object) -> Version:
        old = self.get(version_id)
        new = replace(old, revision=old.revision + 1, **changes)  # type: ignore[arg-type]
        self.versions[version_id] = new
        return new

    def _share(self, version: Version, status: VersionStatus, wanted: int | None) -> int:
        """Checks the two states and the share. Returns the new share of the traffic."""
        if status is VersionStatus.CANARY:
            if wanted is None or not 1 <= wanted <= 99:
                raise StatusChangeRefusedError(
                    "A canary needs a share of the traffic from 1 to 99 percent.",
                    next_step="Choose a share, for example 10.",
                )
            if version.status is VersionStatus.CANARY and wanted != version.traffic_percent:
                return wanted
        refusal = explain_refusal(version.status, status)
        if refusal is not None:
            raise StatusChangeRefusedError(f"{version.name}: {refusal[0]}", next_step=refusal[1])
        return wanted or 0 if status is VersionStatus.CANARY else 0

    def _change(
        self,
        version: Version,
        status: VersionStatus,
        share: int,
        replaces: str | None,
        actor: Actor,
        reason: str,
    ) -> StatusChange:
        line = version.line_id
        live = self._first(line, VersionStatus.LIVE)
        canary = self._first(line, VersionStatus.CANARY)
        if status is VersionStatus.CANARY and canary not in (None, version):
            assert canary is not None
            raise StatusConflictError(
                f"{canary.name} is already the canary of this line, with "
                f"{canary.traffic_percent}% of the traffic.",
                next_step="Finish or stop that rollout first.",
            )
        if status is VersionStatus.LIVE:
            if live is not None and replaces != live.id:
                raise StatusConflictError(
                    f"{live.name} is live in this line. Only one version can be live.",
                    next_step=f"Look at {live.name}, then say that this version replaces it.",
                )
            if live is None and replaces is not None:
                raise StatusConflictError("The version to be replaced is not live any more.")
            if live is not None:
                step_back = version.status is VersionStatus.ROLLBACK_TARGET
                after = VersionStatus.CANDIDATE if step_back else VersionStatus.ROLLBACK_TARGET
                self._write(live, after, 0, actor, f"Replaced by {version.name}. {reason}")
            others = canary is not None and canary.id != version.id
            share = 100 - (canary.traffic_percent if canary is not None and others else 0)
        change = self._write(version, status, share, actor, reason)
        live = self._first(line, VersionStatus.LIVE)
        canary = self._first(line, VersionStatus.CANARY)
        if live is not None:
            rest = 100 - (canary.traffic_percent if canary else 0)
            if rest != live.traffic_percent:
                self._write(live, live.status, rest, actor, reason)
        return change

    def _write(
        self, version: Version, status: VersionStatus, share: int, actor: Actor, reason: str
    ) -> StatusChange:
        change = StatusChange(
            version_id=version.id,
            line_id=version.line_id,
            before=version.status,
            after=status,
            traffic_before=version.traffic_percent,
            traffic_after=share,
            actor=actor,
            reason=reason,
            at=datetime.now(UTC),
        )
        self._update(version.id, status=status, traffic_percent=share, status_changed_at=change.at)
        if status in (VersionStatus.CANDIDATE, VersionStatus.RETIRED):
            self._allowed.discard(version.id)
        self.changes.append(change)
        return change

    def _walk(
        self, root: TraceNode, direction: Direction
    ) -> tuple[list[TraceNode], list[TraceEdge]]:
        reached: dict[tuple[NodeKind, str], TraceNode] = {(root.kind, root.id): root}
        edges = []
        waiting = deque([(root.kind, root.id)])
        while waiting:
            here = waiting.popleft()
            for edge in self._edges:
                source = (edge.source_kind, edge.source_id)
                target = (edge.target_kind, edge.target_id)
                start, end = (
                    (target, source) if direction is Direction.BACKWARD else (source, target)
                )
                if start != here:
                    continue
                edges.append(edge)
                if end not in reached:
                    reached[end] = self._nodes[end]
                    waiting.append(end)
        return list(reached.values())[1:], edges

    def _link_version(self, version: Version) -> None:
        node = _node(NodeKind.VERSION, version.id, f"SAMPLE {version.name}")
        run = _node(NodeKind.RUN, version.run_id, f"SAMPLE run of {version.name}")
        self.link(run, node)
        self.link(_node(NodeKind.BASE_MODEL, version.base.model_id, version.base.name), run)
        for dataset in version.datasets:
            self.link(
                _node(NodeKind.DATASET_VERSION, dataset.dataset_version_id, "SAMPLE dataset"), run
            )
        for teacher in version.teachers:
            for dataset in version.datasets:
                self.link(
                    _node(NodeKind.TEACHER, teacher.model_id, teacher.name),
                    self._nodes[(NodeKind.DATASET_VERSION, dataset.dataset_version_id)],
                )
        if version.parent_version_id is not None:
            self.link(self._nodes[(NodeKind.VERSION, version.parent_version_id)], run)

    def _add_samples(self) -> None:
        self._add_sample_links()
        states = {
            RETIRED_VERSION_ID: VersionStatus.RETIRED,
            ROLLBACK_VERSION_ID: VersionStatus.ROLLBACK_TARGET,
            LIVE_VERSION_ID: VersionStatus.LIVE,
        }
        ids = (
            RETIRED_VERSION_ID,
            ROLLBACK_VERSION_ID,
            LIVE_VERSION_ID,
            PASSED_VERSION_ID,
            FAILED_GATE_VERSION_ID,
            FAILED_RUN_VERSION_ID,
            DAMAGED_VERSION_ID,
        )
        for number, version_id in enumerate(ids, start=1):
            at = SAMPLE_START + timedelta(days=number)
            failed_run = version_id == FAILED_RUN_VERSION_ID
            new = replace(
                sample_new_version(f"sample-run-{number}"),
                origin=VersionOrigin.FAILED_RUN if failed_run else VersionOrigin.RUN,
                note="SAMPLE: the last checkpoint before the disk was full" if failed_run else None,
                trained_at=at,
                datasets=(
                    DatasetRef(
                        dataset_version_id=(
                            SAMPLE_IMPORTED_DATASET_VERSION_ID
                            if version_id == RETIRED_VERSION_ID
                            else SAMPLE_DATASET_VERSION_ID
                        ),
                        digest=sample_digest("dataset"),
                    ),
                ),
            )
            status = states.get(version_id, VersionStatus.CANDIDATE)
            version = Version(
                id=version_id,
                line_id=new.line_id,
                project_id=SAMPLE_PROJECT_ID,
                number=number,
                run_id=new.run_id,
                origin=new.origin,
                base=new.base,
                method=new.method,
                datasets=tuple(new.datasets),
                teachers=tuple(new.teachers),
                files=tuple(new.files),
                owner_name=new.owner_name,
                status=status,
                traffic_percent=100 if status is VersionStatus.LIVE else 0,
                revision=1,
                registered_at=at,
                status_changed_at=at,
                scores=() if failed_run else _sample_scores(number, at),
                settings=new.settings,
                precision=new.precision,
                trained_at=at,
                note=new.note,
            )
            self.versions[version_id] = version
            self._new[new.run_id] = new
            self._link_version(version)
        for version_id in (ROLLBACK_VERSION_ID, LIVE_VERSION_ID, PASSED_VERSION_ID):
            self.allow(version_id)
        self.damage(DAMAGED_VERSION_ID, "The file adapter_model.safetensors is missing.")

    def _add_sample_links(self) -> None:
        dataset = _node(
            NodeKind.DATASET_VERSION, SAMPLE_DATASET_VERSION_ID, "SAMPLE Claims questions v1"
        )
        documents = (
            _node(NodeKind.DOCUMENT, SAMPLE_DOCUMENT_ID, "SAMPLE guide 1.pdf"),
            replace(
                _node(NodeKind.DOCUMENT, SAMPLE_DELETED_DOCUMENT_ID, "SAMPLE guide 2.pdf"),
                deleted=True,
            ),
        )
        folder = _node(NodeKind.FOLDER, "/Sample/Claims", "SAMPLE /Sample/Claims")
        for d, document in enumerate(documents, start=1):
            self.link(folder, document)
            for c in (1, 2):
                chunk = _node(
                    NodeKind.CHUNK,
                    f"01900000-0000-7000-8002-{d:06d}{c:06d}",
                    f"SAMPLE guide {d}.pdf, page {c}",
                )
                row = _node(NodeKind.ROW, f"sample-row-{d}-{c}", f"SAMPLE pair {d}.{c}")
                self.link(document, chunk)
                self.link(chunk, row)
                self.link(row, dataset)
        imported = _node(
            NodeKind.DATASET_VERSION, SAMPLE_IMPORTED_DATASET_VERSION_ID, "SAMPLE imported pairs"
        )
        self._nodes[(imported.kind, imported.id)] = imported
        self._gaps[(imported.kind, imported.id)] = TraceGap(
            kind=imported.kind,
            id=imported.id,
            reason="This dataset was imported without its sources, so the trace ends here.",
            is_error=False,
        )


class FakeExports:
    """Keeps the promises of ``Exports``. Its ZIP file holds one text and the list of the content.
    ``take_in`` registers a made-up version, with the name and number of files of the sample one."""

    is_fake = True

    def __init__(self, registry: FakeRegistry | None = None) -> None:
        self.registry = registry or FakeRegistry()
        self.exports: dict[str, Export] = {}
        self._ids = itertools.count(1)

    def choice(self, version_id: str) -> ExportChoice:
        version = self.registry.get(version_id)
        return ExportChoice(
            model=tuple(ExportPart(name=f.name, size_bytes=f.size_bytes) for f in version.files),
            base=ExportPart(name=version.base.name, reason="The stand-in has no base model."),
            datasets=(ExportPart(name=_SAMPLE_DATASET.name),),
            tests=(),
            licences=(_SAMPLE_LICENCE,),
        )

    def prepare(self, version_id: str, wanted: ExportWanted) -> Export:
        version = self.registry.get(version_id)
        damaged = why_unusable(version.name, version.health, version.health_reason)
        if damaged is not None:
            raise damaged
        base = version.base
        content = ExportList(
            format=EXPORT_FORMAT,
            made_at=SAMPLE_START,
            made_with="SAMPLE stand-in",
            sample_data=True,
            version=ListedVersion(
                id=version.id,
                line_name="SAMPLE model line",
                number=version.number,
                run_id=version.run_id,
                origin=version.origin,
                method=version.method,
                base=ListedBase(
                    model_id=base.model_id,
                    name=base.name,
                    revision=base.revision,
                    digest=base.digest,
                    licence=base.licence,
                    repository=None,
                ),
                owner_name=version.owner_name,
                teachers=[],
                settings=dict(version.settings),
                precision=version.precision,
                trained_at=version.trained_at,
                note=version.note,
                files={},
            ),
            signature=None,
            datasets=[_SAMPLE_DATASET] if wanted.datasets else [],
            tests=[],
            licences=[_SAMPLE_LICENCE],
            left_out=[NotInExport(what="The weights", reason="The stand-in has none.")],
            files=[
                ListedFile(
                    path="README.md",
                    sha256=hashlib.sha256(_SAMPLE_GUIDE).hexdigest(),
                    size_bytes=len(_SAMPLE_GUIDE),
                    kind=FileKind.GUIDE,
                )
            ],
        )
        export = Export(
            id=f"01900000-0000-7000-8018-{next(self._ids):012d}",
            version_id=version.id,
            file_name=f"SAMPLE model line {version.name}.zip",
            size_bytes=len(_SAMPLE_GUIDE) + len(_list_bytes(content)),
            content=content,
            made_at=SAMPLE_START,
        )
        self.exports[export.id] = export
        return export

    def get(self, export_id: str) -> Export:
        if export_id not in self.exports:
            raise ExportNotFoundError("This export does not exist.")
        return self.exports[export_id]

    def stream(self, export_id: str) -> Iterator[bytes]:
        content = self.get(export_id).content
        file = BytesIO()
        with zipfile.ZipFile(file, "w") as archive:
            for name, data in (("README.md", _SAMPLE_GUIDE), (_LIST, _list_bytes(content))):
                archive.writestr(zipfile.ZipInfo(name), data)  # with a time that is always the same
        data = file.getvalue()
        return iter([data[:100], data[100:]])

    def look(self, file: Path) -> ReceivedExport:
        try:
            with zipfile.ZipFile(file) as archive:
                content = ExportList.model_validate_json(archive.read(_LIST))
        except (zipfile.BadZipFile, KeyError, ValueError) as error:
            raise NotAnExportError("This file is not complete.") from error
        return ReceivedExport(
            content=content, size_bytes=file.stat().st_size, key_fingerprint=None, key_state=None
        )

    def take_in(
        self,
        file: Path,
        *,
        line_id: str,
        note: str,
        with_datasets: bool = True,
        with_tests: bool = True,
    ) -> Imported:
        content = self.look(file).content
        new = replace(
            sample_new_version(f"import-{content.version.id}", line_id),
            origin=VersionOrigin.IMPORT,
            note=note,
        )
        known = self.registry.find_by_run(new.run_id)
        return Imported(
            version=known or self.registry.register(new),
            datasets=tuple(
                ReceivedDataset(
                    name=f"{it.name}, version {it.number}",
                    version_id=it.version_id,
                    has_same_digest=True,
                )
                for it in (content.datasets if with_datasets else ())
            ),
            tests=(),
        )


def _list_bytes(content: ExportList) -> bytes:
    return content.model_dump_json().encode()


class FakeGates:
    """Implements ``Gates`` in memory. Nothing is stored or logged."""

    is_fake = True

    def __init__(self, *, on: bool = False, clock: Callable[[], datetime] | None = None) -> None:
        self.now = clock or (lambda: datetime.now(UTC))
        self.gates: dict[str, Gate] = {}
        self.decisions: dict[str, GateDecision] = {}
        self.owners: dict[GateKind, GateOwner] = {}
        self._settings: dict[tuple[str, GateKind], GateSetting] = {}
        self._on = on
        self._lock = threading.RLock()

    def approve_all(self, reason: str = "Made-up reason.") -> None:
        """Approve every open gate. One with problems gets an override for a day."""
        for gate in self.list_gates(states=(GateState.OPEN,), limit=MAX_LIMIT).items:
            override = GateOverride(
                approver_name="Sample person", ends_at=self.now() + timedelta(days=1)
            )
            self.decide(
                gate.id,
                seen=gate.request.digest,
                approve=True,
                reason=reason,
                override=override if gate.request.problems else None,
            )

    def require(self, request: GateRequest, *, actor: Actor | None = None) -> GateDecision:
        with self._lock:
            check = self.check_gate(request)
            if check.is_allowed and check.decision is not None:
                return check.decision
            if not self._setting(request.project_id, request.kind).is_on and not request.problems:
                gate = self.open_gate(request, actor=actor)
                return self._decide(gate, True, check.reason, None, THE_APP, automatic=True)
            raise GateOpenError(self.open_gate(request, actor=actor))

    def decide_by_rule(
        self, request: GateRequest, *, allowed_by: Actor, reason: str
    ) -> GateDecision:
        gate = self.open_gate(request, actor=THE_APP)
        return self._decide(gate, True, reason, None, allowed_by, automatic=True)

    def check_gate(self, request: GateRequest) -> GateCheck:
        newest = next(
            (
                decision
                for decision in reversed(self.decisions.values())
                if _asked(decision.request) == _asked(request)
            ),
            None,
        )
        reason = why_not(request, newest, self.now())
        if reason is None and newest is not None:
            return GateCheck(is_allowed=True, reason=newest.reason, decision=newest)
        setting = self._setting(request.project_id, request.kind)
        if not setting.is_on and not request.problems:
            why = f"This gate is off for the project. {setting.reason or ''}".strip()
            return GateCheck(is_allowed=True, reason=why, decision=None)
        return GateCheck(is_allowed=False, reason=reason or "", decision=newest)

    def open_gate(self, request: GateRequest, *, actor: Actor | None = None) -> Gate:
        with self._lock:
            for gate in self.gates.values():
                if gate.state is GateState.OPEN and _asked(gate.request) == _asked(request):
                    return self._bring_up_to_date(gate, request)
            return self._store(request, actor)

    def get_gate(self, gate_id: str) -> Gate:
        with self._lock:
            gate = self.gates.get(gate_id)
            if gate is None:
                raise GateNotFoundError(f"There is no decision page with the ID {gate_id}.")
            owner = self.owners.get(gate.request.kind)
            if gate.state is not GateState.OPEN or owner is None:
                return gate
            request = owner.refresh(gate.request)
            if request is None:
                return self.withdraw_gate(gate_id, reason="The step is no longer possible.")
            return self._bring_up_to_date(gate, request)

    def list_gates(
        self,
        *,
        project_id: str | None = None,
        kinds: Sequence[GateKind] = (),
        states: Sequence[GateState] = (),
        cursor: str | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> GatePage:
        start, end = _window(cursor, limit)
        found = [
            gate
            for gate in reversed(self.gates.values())
            if project_id in (None, gate.request.project_id)
            and (not kinds or gate.request.kind in kinds)
            and (not states or gate.state in states)
        ]
        return GatePage(
            items=tuple(found[start:end]), next_cursor=str(end) if end < len(found) else None
        )

    def decide(
        self,
        gate_id: str,
        *,
        seen: str,
        approve: bool,
        reason: str,
        override: GateOverride | None = None,
        actor: Actor | None = None,
    ) -> GateDecision | None:
        """A person with an ID cannot approve what they asked for, as on the team server."""
        who = actor or LOCAL_USER
        with self._lock:
            gate = self.get_gate(gate_id)
            if gate.state is not GateState.OPEN:
                raise GateClosedError("This was decided or withdrawn already.")
            if gate.request.digest != seen:
                raise GateChangedError("The evidence changed since you opened this page.")
            check_answer(
                gate.request, approve=approve, reason=reason, override=override, now=self.now()
            )
            if approve:
                if who.id and who.id == gate.opened_by.id:
                    raise OwnWorkError(f"{who.name} asked for this decision.")
                if who in (it.by for it in gate.approvals if not it.is_outdated):
                    raise GateRefusedError(
                        f"{who.name} approved this already.", next_step="Ask another person."
                    )
                approval = GateApproval(by=who, at=self.now(), reason=reason.strip())
                gate = replace(gate, approvals=(*gate.approvals, approval))
                self.gates[gate.id] = gate
                needed = self._setting(gate.request.project_id, gate.request.kind).approvals_needed
                if sum(not it.is_outdated for it in gate.approvals) < needed:
                    return None
            decision = self._decide(gate, approve, reason, override, actor)
        if gate.request.kind in self.owners:
            self.owners[gate.request.kind].decided(decision)
        return decision

    def withdraw_gate(self, gate_id: str, *, reason: str, actor: Actor | None = None) -> Gate:
        with self._lock:
            gate = self.gates.get(gate_id)
            if gate is None:
                raise GateNotFoundError(f"There is no decision page with the ID {gate_id}.")
            if gate.state is not GateState.OPEN:
                raise GateClosedError("This was decided or withdrawn already.")
            self.gates[gate_id] = replace(gate, state=GateState.WITHDRAWN)
            return self.gates[gate_id]

    def end_decision(
        self, decision_id: str, *, reason: str, actor: Actor | None = None
    ) -> GateDecision:
        with self._lock:
            decision = self.decisions.get(decision_id)
            if decision is None:
                raise GateNotFoundError(f"There is no decision with the ID {decision_id}.")
            if not reason.strip():
                raise GateRefusedError("Say why the decision ends.", next_step="Write a reason.")
            if decision.ended_at is None:
                decision = replace(decision, ended_at=self.now(), end_reason=reason.strip())
                self.decisions[decision_id] = decision
                gate = self.gates[decision.gate_id]
                self.gates[gate.id] = replace(gate, decision=decision)
            return decision

    def decisions_about(
        self, subject_id: str, *, kind: GateKind | None = None
    ) -> tuple[GateDecision, ...]:
        return tuple(
            decision
            for decision in reversed(self.decisions.values())
            if kind in (None, decision.request.kind)
            and any(subject.id == subject_id for subject in decision.request.subjects)
        )

    def gate_settings(self, project_id: str) -> tuple[GateSetting, ...]:
        return tuple(self._setting(project_id, kind) for kind in GateKind)

    def set_gate(
        self,
        project_id: str,
        kind: GateKind,
        *,
        is_on: bool,
        reason: str,
        approvals_needed: int | None = None,
        actor: Actor | None = None,
    ) -> GateSetting:
        if not reason.strip():
            raise GateRefusedError(
                "Turning a gate on or off needs a reason.",
                next_step="Write one sentence that says why.",
            )
        needed = self._setting(project_id, kind).approvals_needed
        if approvals_needed is not None:
            needed = approvals_needed
        check_approvals_needed(needed)
        setting = GateSetting(
            kind=kind,
            is_on=is_on,
            approvals_needed=needed,
            reason=reason.strip(),
            changed_by=actor or LOCAL_USER,
            changed_at=self.now(),
        )
        self._settings[project_id, kind] = setting
        for gate in list(self.gates.values()):
            if (gate.request.project_id, gate.request.kind) == (project_id, kind):
                self.gates[gate.id] = replace(gate, approvals_needed=needed)
        return setting

    def provide_owner(self, kind: GateKind, owner: GateOwner) -> None:
        self.owners[kind] = owner

    def _setting(self, project_id: str, kind: GateKind) -> GateSetting:
        unchanged = GateSetting(kind=kind, is_on=self._on)
        return self._settings.get((project_id, kind), unchanged)

    def _store(self, request: GateRequest, actor: Actor | None) -> Gate:
        now = self.now()
        gate = Gate(
            id=f"01900000-0000-7000-8017-{len(self.gates) + 1:012d}",
            state=GateState.OPEN,
            request=request,
            opened_by=actor or LOCAL_USER,
            opened_at=now,
            changed_at=now,
            approvals_needed=self._setting(request.project_id, request.kind).approvals_needed,
        )
        self.gates[gate.id] = gate
        return gate

    def _bring_up_to_date(self, gate: Gate, request: GateRequest) -> Gate:
        if gate.request.digest != request.digest:
            old = tuple(replace(it, is_outdated=True) for it in gate.approvals)
            gate = replace(gate, request=request, changed_at=self.now(), approvals=old)
            self.gates[gate.id] = gate
        return gate

    def _decide(
        self,
        gate: Gate,
        approve: bool,
        reason: str,
        override: GateOverride | None,
        actor: Actor | None,
        *,
        automatic: bool = False,
    ) -> GateDecision:
        decision = GateDecision(
            id=f"01900000-0000-7000-8018-{len(self.decisions) + 1:012d}",
            gate_id=gate.id,
            request=gate.request,
            is_approved=approve,
            reason=reason.strip(),
            requested_by=gate.opened_by,
            decided_by=actor or LOCAL_USER,
            decided_at=self.now(),
            override=override,
            is_automatic=automatic,
            approvals=tuple(it for it in gate.approvals if approve and not it.is_outdated),
        )
        self.decisions[decision.id] = decision
        state = GateState.APPROVED if approve else GateState.REFUSED
        self.gates[gate.id] = replace(gate, state=state, decision=decision)
        return decision


def _asked(request: GateRequest) -> tuple[object, ...]:
    """The same question, whatever the evidence says and whichever version it is about."""
    subjects = tuple(sorted((it.type, it.id) for it in request.subjects))
    return request.kind, request.project_id, request.line_id, subjects


def _release_of(version: Version) -> GateRequest:
    name = f"SAMPLE {version.name}"
    return GateRequest(
        kind=GateKind.PROMOTION,
        project_id=version.project_id,
        title=f"Release {name}",
        subjects=(
            GateSubject(type="version", id=version.id, name=name, version=version.files[0].digest),
        ),
        line_id=version.line_id,
    )


def _node(kind: NodeKind, id: str, label: str) -> TraceNode:
    return TraceNode(kind=kind, id=id, label=label, digest=sample_digest(id))


def _sample_scores(number: int, at: datetime) -> tuple[Score, ...]:
    value = 0.80 + number / 100
    return tuple(
        Score(
            evaluation_id=f"sample-evaluation-{number}",
            test_set_version_id="sample-test-set-1",
            against=against,
            value=value,
            low=round(value - 0.03, 4),
            high=round(value + 0.03, 4),
            cases=500,
            measured_at=at,
        )
        for against in ScoreAgainst
    )


def _score_key(score: Score) -> tuple[str, str, ScoreAgainst, str | None]:
    return score.evaluation_id, score.test_set_version_id, score.against, score.slice_name


def _content(new: NewVersion) -> tuple[object, ...]:
    """What makes two registrations of one run the same."""
    return (
        new.line_id,
        new.base.digest,
        new.method,
        sorted((d.dataset_version_id, d.digest, d.role) for d in new.datasets),
        sorted((f.name, f.digest) for f in new.files),
    )


def _window(cursor: str | None, limit: int) -> tuple[int, int]:
    if not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"limit must be from 1 to {MAX_LIMIT}")
    if cursor is not None and not cursor.isdigit():
        raise InvalidCursorError("This place in the list is not valid.")
    start = int(cursor or 0)
    return start, start + limit

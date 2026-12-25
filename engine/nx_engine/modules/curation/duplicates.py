"""Looks for copies, shows them, and removes them when a person says so (CUR-3, CUR-4).

Looking changes nothing. It leaves pairs that are alike at the lowest limit that a user
can set. The groups are made from these pairs, so another limit shows its result at once.
A removal is a row that can be undone. The document itself is never touched.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from itertools import batched, chain
from typing import Any

import numpy as np
import numpy.typing as npt
import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.llm import (
    CallContext,
    CallRefusedError,
    CancelToken,
    Llm,
    LlmCallFailedError,
)
from nx_engine.contracts.security import DetailValue, Security
from nx_engine.contracts.sources import (
    Document,
    DocumentFilter,
    Sources,
    SourcesError,
    iter_documents,
)
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import Page, PageRequest, utc_now

from . import originals, settings
from .classification import Classification
from .classify.parts import choose_parts
from .copies import clusters as grouping
from .copies.clusters import Candidate, Pair
from .copies.difference import Segment, difference
from .copies.fingerprint import (
    PLACES,
    Fingerprint,
    Hashes,
    estimated_likeness,
    fingerprint,
    likeness,
    paragraph_digest,
    paragraphs_of,
    plain,
)
from .copies.pairs import (
    LOWEST_MEANING,
    LOWEST_NEAR,
    estimates,
    meaning_pairs,
    near_candidates,
    unit,
)
from .models import (
    DuplicateClusterRow,
    DuplicateKeepRow,
    DuplicateMemberRow,
    DuplicatePairRow,
    FingerprintRow,
    RemovalRow,
    TemplatePartRow,
    TemplateUseRow,
    VectorRow,
)
from .runs import Progress
from .screening import CleanDocument, DocumentHeldError, Screening
from .versions.reading import names_differ

STEP = "duplicates"
REPORT = "duplicates_report"

#: Tokens of each document whose meaning is compared (proposed).
MEANING_TOKENS = 500
#: A meaning needs some words. Below this only the text is compared.
MEANING_WORDS = 20
EMBED_AT_ONCE = 32
#: An estimate below the lowest limit by this much is never above it in truth.
_ESTIMATE_ROOM = 0.12

#: A paragraph with at least this many words, in at least this many documents, may be a
#: part of a template.
TEMPLATE_WORDS = 6
TEMPLATE_DOCUMENTS = 5
_TEMPLATES_SHOWN = 100


class MemberState(StrEnum):
    KEEP = "keep"
    SUGGESTED = "suggested"
    LOOK = "look"
    KEPT_BY_HAND = "kept_by_hand"
    REMOVED = "removed"


class LookReason(StrEnum):
    """Why the app does not suggest a removal, and a person has to compare the two."""

    NUMBERS = "numbers"
    NEGATIONS = "negations"
    #: The names have another version number or date. See `old_versions.py`.
    VERSIONS = "versions"
    MEANING_ONLY = "meaning_only"
    INDIRECT = "indirect"


class ClusterFilter(StrEnum):
    #: Something is suggested, or somebody has to look.
    OPEN = "open"
    LOOK = "look"
    REMOVED = "removed"
    ALL = "all"


@dataclass(frozen=True, slots=True)
class DuplicateSettings:
    #: Share of common word groups from which two texts are near copies (0.8, proposed).
    near: float = 0.8
    #: Likeness of the vectors from which two texts mean the same (0.85, proposed). See
    #: docs/decisions/E10.2.md for what the default model gave on made-up texts.
    meaning: float = 0.85
    use_meaning: bool = True
    #: Compare the meaning of texts in different languages too.
    across_languages: bool = False


@dataclass(frozen=True, slots=True)
class Report:
    """What the last look for copies did."""

    finished_at: str
    documents: int
    held: int
    not_readable: int
    same_text: int
    near: int
    #: Empty when the meaning was not compared.
    meaning: int | None
    meaning_skipped: str | None
    meaning_next_step: str | None
    #: How long each step took.
    seconds: dict[str, float]
    #: Digest of the settings, rules and template parts that it worked with.
    made_with: str


@dataclass(frozen=True, slots=True)
class Effect:
    """What one limit would do."""

    limit: float
    groups: int
    copies: int


@dataclass(frozen=True, slots=True)
class Lost:
    """Copies whose kept document is gone, and the one to bring back."""

    kept_document_id: str
    removed_document_ids: tuple[str, ...]
    suggested_document_id: str


@dataclass(frozen=True, slots=True)
class Batch:
    id: str
    created_at: datetime
    documents: int
    #: How many of them are still removed.
    removed: int


@dataclass(slots=True)
class _Read:
    """One document while the app looks for copies."""

    document: Document
    print: Fingerprint
    language: str | None
    meaning_text: str
    #: Place and number of its word groups in the scratch file. `None` when the user
    #: deleted the original, and only what was stored about it is left.
    groups_at: int | None
    groups: int


@dataclass(slots=True)
class _Found:
    pairs: dict[tuple[str, str], Pair] = field(default_factory=dict)

    def add(
        self,
        one: str,
        two: str,
        *,
        same_text: bool = False,
        overlap: float | None = None,
        meaning: float | None = None,
    ) -> None:
        key = (min(one, two), max(one, two))
        known = self.pairs.get(key, Pair(*key, same_text=False, overlap=None, meaning=None))
        self.pairs[key] = replace(
            known,
            same_text=known.same_text or same_text,
            overlap=known.overlap if overlap is None else overlap,
            meaning=known.meaning if meaning is None else meaning,
        )


class Duplicates:
    def __init__(self, screening: Screening, classification: Classification) -> None:
        self._screening = screening
        self._classification = classification

    # ---- Settings ----------------------------------------------------------------------

    def settings(self, project_id: str) -> DuplicateSettings:
        return DuplicateSettings(**settings.load(project_id, STEP))

    def save_settings(self, project_id: str, new: DuplicateSettings) -> DuplicateSettings:
        """Change the limits. The groups follow at once, and nothing is removed."""
        if not LOWEST_NEAR <= new.near <= 1 or not LOWEST_MEANING <= new.meaning <= 1:
            raise InvalidError(
                f"The limit for near copies goes from {LOWEST_NEAR:.0%} to 100%, and the limit "
                f"for the same meaning from {LOWEST_MEANING:.0%} to 100%.",
                next_step="Enter a higher number. Below that, documents have little in common.",
                code="curation.limit_not_valid",
            )
        with db.session() as session:
            details: dict[str, DetailValue] = {
                "near": f"{new.near:g}",
                "meaning": f"{new.meaning:g}",
                "use_meaning": new.use_meaning,
                "across_languages": new.across_languages,
            }
            settings.save(session, project_id, STEP, asdict(new), details)
            self._group(session, project_id, new)
        return new

    def report(self, project_id: str) -> Report | None:
        value = settings.load(project_id, REPORT)
        return Report(**value) if value else None

    def made_with(self, project_id: str) -> str:
        """Changes with everything that needs a new look at the documents."""
        now = self.settings(project_id)
        content = [
            now.use_meaning,
            now.across_languages,
            sorted(self._ignored(project_id)),
            self._screening.redaction_version(project_id),
        ]
        return hashlib.sha256(json.dumps(content).encode()).hexdigest()[:16]

    # ---- Look for copies ---------------------------------------------------------------

    def find(self, project_id: str, progress: Progress) -> None:
        """Compare all ready documents. This replaces the groups, and removes nothing."""
        chosen = self.settings(project_id)
        made_with = self.made_with(project_id)
        ignored = self._ignored(project_id)
        documents = [
            replace(document, project_id=project_id)
            for document in iter_documents(
                registry.get(Sources), DocumentFilter(project_id=project_id)
            )
        ]
        old = self._deleted(project_id)
        progress.total = (len(documents) + len(old)) * (2 if chosen.use_meaning else 1)
        found = _Found()
        seconds: dict[str, float] = {}
        templates = _Templates()
        with tempfile.TemporaryFile() as scratch:
            started = time.monotonic()
            reads: list[_Read] = []
            for document in documents:
                try:
                    clean = self._screening.clean_document(document)
                except DocumentHeldError:
                    progress.counts["held"] += 1
                except SourcesError:
                    progress.counts["not_readable"] += 1
                else:
                    paragraphs = paragraphs_of(clean.redacted, clean.source.passages)
                    templates.count(document.id, paragraphs)
                    left = [p for p in paragraphs if paragraph_digest(p) not in ignored]
                    print_, groups = fingerprint(left)
                    if print_.word_count:
                        place = scratch.tell()
                        scratch.write(groups.tobytes())
                        text = _meaning_text(clean, ignored) if chosen.use_meaning else ""
                        language = clean.languages[0] if clean.languages else None
                        reads.append(_Read(document, print_, language, text, place, len(groups)))
                progress.step()
            reads += old
            progress.step(len(old))
            seconds["reading"] = time.monotonic() - started

            started = time.monotonic()
            firsts = _same_text(reads, found)
            same = len(reads) - len(firsts)

            def alike(one: _Read, two: _Read) -> float:
                groups = []
                for read in (one, two):
                    if read.groups_at is None:
                        return estimated_likeness(one.print.signature, two.print.signature)
                    scratch.seek(read.groups_at)
                    groups.append(np.frombuffer(scratch.read(read.groups * 4), dtype=np.uint32))
                return likeness(*groups)

            near = 0
            signatures = np.stack([r.print.signature for r in firsts]) if firsts else _NO_PRINTS
            candidates = near_candidates(signatures)
            likely = candidates[estimates(signatures, candidates) >= LOWEST_NEAR - _ESTIMATE_ROOM]
            for one, two in likely.tolist():
                progress.check()
                overlap = alike(firsts[one], firsts[two])
                if overlap >= LOWEST_NEAR:
                    near += 1
                    found.add(firsts[one].document.id, firsts[two].document.id, overlap=overlap)
            seconds["comparing_text"] = time.monotonic() - started

        progress.counts["same_text"] = same
        progress.counts["near"] = near
        report = Report(
            finished_at=utc_now().isoformat(),
            documents=len(reads),
            held=progress.counts["held"],
            not_readable=progress.counts["not_readable"],
            same_text=same,
            near=near,
            meaning=None,
            meaning_skipped="You turned the comparison of meanings off.",
            meaning_next_step="Turn it on under “Limits”.",
            seconds=seconds,
            made_with=made_with,
        )
        if chosen.use_meaning:
            report = replace(
                report,
                meaning_skipped="The meaning was not compared to the end.",
                meaning_next_step="Look for copies again. What is done stays done.",
            )
        # The first two steps take minutes, and the third can take hours without a graphics
        # card. So their result is stored first, and stays when the third one stops.
        with db.session() as session:
            _store_prints(session, project_id, reads)
            templates.store(session, project_id, ignored, [read.document.id for read in old])
            self._store_pairs(session, project_id, found, report)
        if not chosen.use_meaning:
            return

        started = time.monotonic()
        long_enough = [read for read in firsts if read.print.word_count >= MEANING_WORDS]
        progress.step(len(documents) + len(old) - len(long_enough))
        try:
            vectors = self._vectors(project_id, long_enough, progress)
        except (CallRefusedError, LlmCallFailedError) as error:
            report = replace(
                report, meaning_skipped=error.detail, meaning_next_step=error.next_step
            )
        else:
            seconds["reading_meaning"] = time.monotonic() - started
            started = time.monotonic()
            meaning = _same_meaning(long_enough, vectors, chosen.across_languages, found)
            seconds["comparing_meaning"] = time.monotonic() - started
            progress.counts["meaning"] = meaning
            report = replace(report, meaning=meaning, meaning_skipped=None, meaning_next_step=None)
        progress.check()
        with db.session() as session:
            report = replace(report, finished_at=utc_now().isoformat())
            self._store_pairs(session, project_id, found, report)

    def _deleted(self, project_id: str) -> list[_Read]:
        """Documents without an original, as they were when copies were looked for last.

        They stay in their groups, so that a copy never ends up on both sides of a split.
        """
        documents = originals.deleted(project_id)
        held = self._screening.held(project_id)
        with db.read_session() as session:
            rows = session.scalars(
                sa.select(FingerprintRow).where(FingerprintRow.project_id == project_id)
            )
            return [
                _Read(
                    documents[row.document_id],
                    Fingerprint(
                        row.text_digest,
                        row.word_count,
                        np.frombuffer(row.signature, dtype="<u4"),
                        row.numbers_digest,
                        row.negations_digest,
                    ),
                    row.language,
                    meaning_text="",
                    groups_at=None,
                    groups=0,
                )
                for row in rows
                if row.document_id in documents and row.document_id not in held
            ]

    def _vectors(
        self, project_id: str, reads: Sequence[_Read], progress: Progress
    ) -> dict[str, _Vector]:
        """The meaning of each document. What did not change since the last time is reused."""
        with db.read_session() as session:
            rows = session.scalars(sa.select(VectorRow).where(VectorRow.project_id == project_id))
            known = {row.document_id: _Vector(row.data, row.text_digest, row.model) for row in rows}
        texts = {
            read.document.id: read.meaning_text for read in reads if read.groups_at is not None
        }
        # Nobody can read these again, so their numbers count for as long as the model stays.
        old = {
            read.document.id: known[read.document.id]
            for read in reads
            if read.groups_at is None and read.document.id in known
        }
        digests = {
            key: hashlib.sha256(text.encode()).hexdigest()[:24] for key, text in texts.items()
        }
        kept = {
            key: known[key] for key in texts if key in known and known[key].text == digests[key]
        }
        progress.step(len(reads) - len(texts) + len(kept))
        token = CancelToken()
        progress.on_stop(token.cancel)

        def embed(wanted: Sequence[str]) -> dict[str, _Vector]:
            made = {}
            for group in batched(wanted, EMBED_AT_ONCE):
                try:
                    result = registry.get(Llm).embed(
                        [texts[key] for key in group],
                        context=CallContext(project_id=project_id),
                        cancel=token,
                        local_only=True,
                    )
                finally:
                    progress.check()  # a stopped call ends with an error
                model = f"{result.model_id}@{result.model_version}"
                with db.session() as session:
                    for key, vector in zip(group, unit(result.vectors), strict=True):
                        data = vector.astype("<f2").tobytes()
                        made[key] = _Vector(data, digests[key], model)
                        session.merge(
                            VectorRow(
                                document_id=key,
                                project_id=project_id,
                                text_digest=digests[key],
                                model=model,
                                data=data,
                            )
                        )
                progress.step(len(group))
            return made

        new = embed([key for key in texts if key not in kept])
        if new:
            # Vectors of two models cannot be compared.
            model = next(iter(new.values())).model
            older = [key for key, vector in kept.items() if vector.model != model]
            progress.total += len(older)
            new |= embed(older)
        now = kept | new
        models = {vector.model for vector in now.values()}
        return now | {key: vector for key, vector in old.items() if not models - {vector.model}}

    def _store_pairs(
        self, session: Session, project_id: str, found: _Found, report: Report
    ) -> None:
        """Replace the pairs, make the groups from them, and keep the report."""
        session.execute(
            sa.delete(DuplicatePairRow).where(DuplicatePairRow.project_id == project_id)
        )
        for some in batched(found.pairs.values(), 1000):
            session.execute(
                sa.insert(DuplicatePairRow),
                [
                    {
                        "one_id": pair.one,
                        "two_id": pair.two,
                        "project_id": project_id,
                        "same_text": pair.same_text,
                        "overlap": pair.overlap,
                        "meaning": pair.meaning,
                    }
                    for pair in some
                ],
            )
        count = self._group(session, project_id, self.settings(project_id))
        rounded = {name: round(value, 2) for name, value in report.seconds.items()}
        settings.save(
            session,
            project_id,
            REPORT,
            asdict(replace(report, seconds=rounded)),
            {
                "document_count": report.documents,
                "pair_count": len(found.pairs),
                "group_count": count,
            },
        )

    # ---- Groups ------------------------------------------------------------------------

    def effects(self, project_id: str) -> tuple[list[Effect], list[Effect]]:
        """What each limit would show: for near copies, and for the same meaning.

        The other limit stays as it is.
        """
        now = self.settings(project_id)
        with db.read_session() as session:
            pairs = _pairs(session, project_id)

        def effect(limit: float, near: float, meaning: float | None) -> Effect:
            found = grouping.groups(p for p in pairs if grouping.is_link(p, near, meaning))
            return Effect(limit, len(found), sum(len(members) - 1 for members in found))

        meaning = now.meaning if now.use_meaning else None
        return (
            [effect(limit, limit, meaning) for limit in NEAR_LIMITS],
            [effect(limit, now.near, limit) for limit in MEANING_LIMITS] if now.use_meaning else [],
        )

    def _group(
        self,
        session: Session,
        project_id: str,
        now: DuplicateSettings,
        only: Collection[str] | None = None,
    ) -> int:
        """Make the groups again from the pairs, for the limits of now. `only` names the documents of those
        groups that are made again. The others stay as they are."""
        meaning = now.meaning if now.use_meaning else None
        pairs = {
            (pair.one, pair.two): pair
            for pair in _pairs(session, project_id, None if only is None else list(only))
            if only is None or (pair.one in only and pair.two in only)
        }
        found = grouping.groups(p for p in pairs.values() if grouping.is_link(p, now.near, meaning))
        before = {
            document_id: cluster_id
            for document_id, cluster_id in session.execute(
                sa.select(DuplicateMemberRow.document_id, DuplicateMemberRow.cluster_id).where(
                    DuplicateMemberRow.project_id == project_id
                )
            )
            if only is None or document_id in only
        }
        numbers = {
            cluster_id: number
            for cluster_id, number in session.execute(
                sa.select(DuplicateClusterRow.id, DuplicateClusterRow.number).where(
                    DuplicateClusterRow.project_id == project_id
                )
            )
        }
        names = grouping.old_names(found, before)
        next_number = max(numbers.values(), default=0) + 1
        for some in batched(set(before.values()), 500):
            for column in (DuplicateMemberRow.cluster_id, DuplicateClusterRow.id):
                session.execute(sa.delete(column.class_).where(column.in_(some)))
        members = [member for group in found for member in group]
        known = _Known(session, project_id, members, self._classification.usable(project_id))
        for place, group in enumerate(found):
            cluster_id = names.get(place)
            number = numbers.get(cluster_id, 0) if cluster_id else 0
            if not cluster_id or not number:
                cluster_id, number = new_id(), next_number
                next_number += 1
            _write(session, project_id, cluster_id, number, group, pairs, known, now)
        return len(found)

    def forget(self, session: Session, project_id: str, document_id: str) -> None:
        """The document is deleted for good, so the others of its group are compared without it."""
        member, pair = DuplicateMemberRow, DuplicatePairRow
        group = sa.select(member.cluster_id).where(member.document_id == document_id)
        others = session.scalars(
            sa.select(member.document_id).where(
                member.cluster_id.in_(group), member.document_id != document_id
            )
        ).all()
        _hand_over_pairs(session, project_id, document_id)
        session.execute(
            sa.delete(pair).where(sa.or_(pair.one_id == document_id, pair.two_id == document_id))
        )
        session.execute(sa.delete(member).where(member.document_id == document_id))
        if others:
            self._group(session, project_id, self.settings(project_id), only=set(others))

    def _decide_again(self, session: Session, project_id: str, cluster_ids: Sequence[str]) -> None:
        """Work out what to keep in these groups after a decision. Their members stay."""
        now = self.settings(project_id)
        clusters = {key: _cluster(session, key) for key in cluster_ids}
        members: defaultdict[str, list[str]] = defaultdict(list)
        for some in batched(cluster_ids, 500):
            rows = session.execute(
                sa.select(DuplicateMemberRow.cluster_id, DuplicateMemberRow.document_id)
                .where(DuplicateMemberRow.cluster_id.in_(some))
                .order_by(DuplicateMemberRow.document_id)
            )
            for cluster_id, document_id in rows:
                members[cluster_id].append(document_id)
        everybody = [document_id for some in members.values() for document_id in some]
        pairs = {(pair.one, pair.two): pair for pair in _pairs(session, project_id, everybody)}
        known = _Known(session, project_id, everybody, self._classification.usable(project_id))
        numbers = {key: cluster.number for key, cluster in clusters.items()}
        for some in batched(cluster_ids, 500):
            for column in (DuplicateMemberRow.cluster_id, DuplicateClusterRow.id):
                session.execute(sa.delete(column.class_).where(column.in_(some)))
        session.expire_all()
        for key in cluster_ids:
            _write(session, project_id, key, numbers[key], members[key], pairs, known, now)

    def clusters(
        self, project_id: str, page: PageRequest, wanted: ClusterFilter = ClusterFilter.ALL
    ) -> Page[DuplicateClusterRow]:
        row = DuplicateClusterRow
        query = sa.select(row).where(row.project_id == project_id)
        if wanted is ClusterFilter.OPEN:
            query = query.where(row.suggested_count + row.look_count > 0)
        elif wanted is ClusterFilter.LOOK:
            query = query.where(row.look_count > 0)
        elif wanted is ClusterFilter.REMOVED:
            query = query.where(row.removed_count > 0)
        with db.read_session() as session:
            return db.paginate(session, query, page, key=row.id)

    def cluster(self, cluster_id: str) -> tuple[DuplicateClusterRow, list[DuplicateMemberRow]]:
        """A group with its documents, the one to keep first."""
        with db.read_session() as session:
            cluster = _cluster(session, cluster_id)
            members = session.scalars(
                sa.select(DuplicateMemberRow).where(DuplicateMemberRow.cluster_id == cluster_id)
            ).all()
        order = {MemberState.KEEP: 0, MemberState.KEPT_BY_HAND: 1}
        return cluster, sorted(
            members, key=lambda row: (order.get(MemberState(row.state), 2), row.document_id)
        )

    def totals(self, project_id: str) -> Counter[str]:
        """How many documents are in each state, and how many groups there are."""
        with db.read_session() as session:
            rows = session.execute(
                sa.select(DuplicateMemberRow.state, sa.func.count())
                .where(DuplicateMemberRow.project_id == project_id)
                .group_by(DuplicateMemberRow.state)
            )
            totals = Counter({state: count for state, count in rows})
            totals["groups"] = (
                session.scalar(
                    sa.select(sa.func.count()).where(DuplicateClusterRow.project_id == project_id)
                )
                or 0
            )
        return totals

    def cluster_of(self, document_ids: Sequence[str]) -> dict[str, str]:
        """The group of each document that has one. Removed copies have one too."""
        found: dict[str, str] = {}
        with db.read_session() as session:
            for some in batched(document_ids, 500):
                rows = session.execute(
                    sa.select(DuplicateMemberRow.document_id, DuplicateMemberRow.cluster_id).where(
                        DuplicateMemberRow.document_id.in_(some)
                    )
                )
                found.update({document_id: cluster_id for document_id, cluster_id in rows})
        return found

    def compare(self, one_id: str, two_id: str) -> tuple[list[Segment], bool]:
        """What two documents do not have in common, redacted."""
        texts = [
            paragraphs_of(clean.redacted, clean.source.passages)
            for clean in (self._screening.clean(one_id), self._screening.clean(two_id))
        ]
        return difference(*texts)

    # ---- Decisions ---------------------------------------------------------------------

    def state(self, project_id: str) -> str:
        """Changes when another set of documents is suggested. See `remove_suggested`."""
        with db.read_session() as session:
            return _state(_suggested(session, project_id))

    def remove_suggested(self, project_id: str, state: str) -> str:
        """Remove every suggested copy. `state` proves that the user saw exactly these."""
        with db.session() as session:
            members = _suggested(session, project_id)
            if not members or _state(members) != state:
                raise ShownIsOldError
            return self._remove(session, project_id, members)

    def remove(self, cluster_id: str, kept_document_id: str, document_ids: Sequence[str]) -> str:
        """Remove some documents of a group. Returns the ID of the step, to undo it."""
        with db.session() as session:
            cluster = _cluster(session, cluster_id)
            members = session.scalars(
                sa.select(DuplicateMemberRow).where(
                    DuplicateMemberRow.cluster_id == cluster_id,
                    DuplicateMemberRow.document_id.in_(document_ids),
                    DuplicateMemberRow.state.not_in([MemberState.KEEP, MemberState.REMOVED]),
                )
            ).all()
            if cluster.kept_document_id != kept_document_id or len(members) != len(
                set(document_ids)
            ):
                raise ShownIsOldError
            return self._remove(session, cluster.project_id, members)

    def _remove(
        self, session: Session, project_id: str, members: Sequence[DuplicateMemberRow]
    ) -> str:
        batch_id, now = new_id(), utc_now()
        rows = session.execute(
            sa.select(DuplicateClusterRow.id, DuplicateClusterRow.kept_document_id).where(
                DuplicateClusterRow.project_id == project_id
            )
        )
        kept = {cluster_id: document_id for cluster_id, document_id in rows}
        changed: Counter[str] = Counter()
        for some in batched(members, 500):
            session.execute(
                sa.insert(RemovalRow),
                [
                    {
                        "id": new_id(),
                        "project_id": project_id,
                        "batch_id": batch_id,
                        "cluster_id": member.cluster_id,
                        "document_id": member.document_id,
                        "kept_document_id": kept[member.cluster_id],
                        "created_at": now,
                        "undone_at": None,
                    }
                    for member in some
                ],
            )
            ids = [member.document_id for member in some]
            changed.update(member.cluster_id for member in some)
            session.execute(
                sa.delete(DuplicateKeepRow).where(DuplicateKeepRow.document_id.in_(ids))
            )
        self._decide_again(session, project_id, sorted(changed))
        _log(
            session,
            "curation.duplicates_removed",
            project_id,
            batch_id,
            {"document_count": len(members), "group_count": len(changed)},
        )
        return batch_id

    def undo(
        self, project_id: str, *, batch_id: str | None = None, cluster_id: str | None = None
    ) -> int:
        """Bring back what one step removed, or everything that is removed in one group."""
        query = sa.select(RemovalRow).where(
            RemovalRow.project_id == project_id, RemovalRow.undone_at.is_(None)
        )
        if batch_id is not None:
            query = query.where(RemovalRow.batch_id == batch_id)
        if cluster_id is not None:
            query = query.where(
                RemovalRow.document_id.in_(
                    sa.select(DuplicateMemberRow.document_id).where(
                        DuplicateMemberRow.cluster_id == cluster_id
                    )
                )
            )
        with db.session() as session:
            rows = session.scalars(query).all()
            if not rows:
                raise ConflictError(
                    "There is nothing left to undo here.",
                    next_step="Load the list again.",
                    code="curation.nothing_to_undo",
                )
            self._bring_back(session, project_id, rows, batch_id or cluster_id or project_id)
        return len(rows)

    def _bring_back(
        self, session: Session, project_id: str, rows: Sequence[RemovalRow], object_id: str
    ) -> None:
        now = utc_now()
        for row in rows:
            row.undone_at = now
        session.flush()
        documents = [row.document_id for row in rows]
        self._decide_again(session, project_id, _clusters_of(session, documents))
        _log(
            session,
            "curation.duplicates_brought_back",
            project_id,
            object_id,
            {"document_count": len(rows)},
        )

    def keep(self, project_id: str, document_id: str) -> None:
        """Keep this document of its group, in place of the one that the app suggests.

        When it was removed, it comes back, and the copies that were removed in favour of
        the same document now belong to this one.
        """
        with db.session() as session:
            session.merge(
                DuplicateKeepRow(
                    document_id=document_id, project_id=project_id, created_at=utc_now()
                )
            )
            clusters = _clusters_of(session, [document_id])
            others = session.scalars(
                sa.select(DuplicateMemberRow.document_id).where(
                    DuplicateMemberRow.cluster_id.in_(clusters),
                    DuplicateMemberRow.document_id != document_id,
                )
            ).all()
            session.execute(
                sa.delete(DuplicateKeepRow).where(DuplicateKeepRow.document_id.in_(others))
            )
            removal = session.scalar(
                sa.select(RemovalRow).where(
                    RemovalRow.document_id == document_id, RemovalRow.undone_at.is_(None)
                )
            )
            if removal is not None:
                session.execute(
                    sa.update(RemovalRow)
                    .where(
                        RemovalRow.project_id == project_id,
                        RemovalRow.kept_document_id == removal.kept_document_id,
                        RemovalRow.undone_at.is_(None),
                    )
                    .values(kept_document_id=document_id)
                )
                removal.undone_at = utc_now()
            session.flush()
            self._decide_again(session, project_id, clusters)
            _log(session, "curation.duplicate_kept", project_id, document_id, {})

    def keep_all(self, cluster_id: str) -> None:
        """These documents are no copies of each other, or all of them are needed."""
        with db.session() as session:
            cluster = _cluster(session, cluster_id)
            members = session.scalars(
                sa.select(DuplicateMemberRow.document_id).where(
                    DuplicateMemberRow.cluster_id == cluster_id,
                    DuplicateMemberRow.state != MemberState.REMOVED,
                )
            ).all()
            now = utc_now()
            for document_id in members:
                session.merge(
                    DuplicateKeepRow(
                        document_id=document_id, project_id=cluster.project_id, created_at=now
                    )
                )
            session.flush()
            self._decide_again(session, cluster.project_id, [cluster_id])
            _log(
                session,
                "curation.duplicates_all_kept",
                cluster.project_id,
                cluster_id,
                {"document_count": len(members)},
            )

    # ---- What was removed --------------------------------------------------------------

    def removed(self, project_id: str) -> set[str]:
        """The documents that no later step may use, because a copy of them stays."""
        with db.read_session() as session:
            return _removed(session, project_id)

    def batches(self, project_id: str) -> list[Batch]:
        """Every removal, the newest first."""
        left = sa.func.sum(sa.case((RemovalRow.undone_at.is_(None), 1), else_=0))
        with db.read_session() as session:
            rows = session.execute(
                sa.select(
                    RemovalRow.batch_id, sa.func.min(RemovalRow.created_at), sa.func.count(), left
                )
                .where(RemovalRow.project_id == project_id)
                .group_by(RemovalRow.batch_id)
                .order_by(RemovalRow.batch_id.desc())
            )
            return [Batch(id_, at, count, removed or 0) for id_, at, count, removed in rows]

    def lost(self, project_id: str) -> list[Lost]:
        """Removed copies whose kept document is not there any more."""
        by_kept: defaultdict[str, list[str]] = defaultdict(list)
        with db.read_session() as session:
            rows = session.execute(
                sa.select(RemovalRow.kept_document_id, RemovalRow.document_id).where(
                    RemovalRow.project_id == project_id, RemovalRow.undone_at.is_(None)
                )
            )
            for kept_id, document_id in rows:
                by_kept[kept_id].append(document_id)
        removed = {document_id for some in by_kept.values() for document_id in some}
        there = _ready(project_id, [*by_kept, *removed])
        kept = there.keys() | originals.deleted(project_id, by_kept)
        usable = self._classification.usable(project_id)
        found = []
        for kept_id, copies in by_kept.items():
            left = [document_id for document_id in copies if document_id in there]
            if (kept_id in kept and kept_id not in removed) or not left:
                continue
            best, _ = grouping.choose_keeper(
                [_candidate(there[document_id], 0, usable, ()) for document_id in left]
            )
            found.append(Lost(kept_id, tuple(sorted(left)), best))
        return found

    # ---- Parts of templates ------------------------------------------------------------

    def templates(self, project_id: str) -> list[TemplatePartRow]:
        """Paragraphs that stand in many documents, the most frequent first."""
        with db.read_session() as session:
            return list(
                session.scalars(
                    sa.select(TemplatePartRow)
                    .where(TemplatePartRow.project_id == project_id)
                    .order_by(TemplatePartRow.ignored.desc(), TemplatePartRow.document_count.desc())
                )
            )

    def ignore_templates(
        self, project_id: str, part_ids: Collection[str], texts: Sequence[str]
    ) -> None:
        """Choose the parts to leave out when documents are compared. `texts` adds new ones."""
        with db.session() as session:
            rows = session.scalars(
                sa.select(TemplatePartRow).where(TemplatePartRow.project_id == project_id)
            ).all()
            for row in rows:
                row.ignored = row.id in part_ids
            known = {row.digest: row for row in rows}
            for line in {plain(line) for text in texts for line in text.splitlines()} - {""}:
                digest = paragraph_digest(line)
                if digest in known:
                    known[digest].ignored = True
                    continue
                session.add(
                    TemplatePartRow(
                        id=new_id(),
                        project_id=project_id,
                        digest=digest,
                        text=line,
                        document_count=0,
                        ignored=True,
                    )
                )
            _log(
                session,
                "curation.template_parts_changed",
                project_id,
                project_id,
                {"ignored_count": len(part_ids), "added_count": len(texts)},
            )

    @staticmethod
    def _ignored(project_id: str) -> set[str]:
        with db.read_session() as session:
            return set(
                session.scalars(
                    sa.select(TemplatePartRow.digest).where(
                        TemplatePartRow.project_id == project_id, TemplatePartRow.ignored
                    )
                )
            )


NEAR_LIMITS = (0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1.0)
MEANING_LIMITS = (0.7, 0.75, 0.8, 0.85, 0.9, 0.95, 1.0)
_NO_PRINTS: Hashes = np.empty((0, PLACES), dtype=np.uint32)


class ShownIsOldError(ConflictError):
    code = "curation.shown_is_old"

    def __init__(self) -> None:
        super().__init__(
            "The groups changed since they were shown, so nothing was removed.",
            next_step="Look at the groups again, and then confirm.",
        )


# ---- While looking for copies -----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Vector:
    data: bytes
    #: Digest of the text that it stands for.
    text: str
    model: str


class _Templates:
    """Counts paragraphs that stand in several documents."""

    def __init__(self) -> None:
        self._counts: Counter[str] = Counter()
        self._texts: dict[str, str] = {}
        self._in: dict[str, npt.NDArray[np.uint64]] = {}
        """The paragraphs of each document, short enough for many thousand documents."""

    def count(self, document_id: str, paragraphs: Iterable[str]) -> None:
        seen = set()
        for paragraph in paragraphs:
            if paragraph.count(" ") < TEMPLATE_WORDS - 1:
                continue
            digest = paragraph_digest(paragraph)
            if digest in seen:
                continue
            seen.add(digest)
            self._counts[digest] += 1
            if self._counts[digest] == TEMPLATE_DOCUMENTS:
                self._texts[digest] = paragraph[:2000]
        self._in[document_id] = np.array([_short(digest) for digest in seen], dtype=np.uint64)

    def store(
        self, session: Session, project_id: str, ignored: set[str], not_read: Sequence[str]
    ) -> None:
        """Keep the most frequent ones, and those that the user ignores. `not_read` has the documents whose
        text is not here any more. What was known about them stays."""
        most = [d for d, count in self._counts.most_common(_TEMPLATES_SHOWN) if d in self._texts]
        rows = session.scalars(
            sa.select(TemplatePartRow).where(TemplatePartRow.project_id == project_id)
        ).all()
        known = {row.digest: row for row in rows}
        for digest, row in known.items():
            row.document_count = self._counts[digest]
            if digest not in ignored and digest not in most:
                session.delete(row)
        session.add_all(
            TemplatePartRow(
                id=new_id(),
                project_id=project_id,
                digest=digest,
                text=self._texts[digest],
                document_count=self._counts[digest],
                ignored=False,
            )
            for digest in most
            if digest not in known
        )
        session.flush()
        self._store_uses(session, project_id, not_read)

    def _store_uses(self, session: Session, project_id: str, not_read: Sequence[str]) -> None:
        part, use = TemplatePartRow, TemplateUseRow
        there = session.execute(
            sa.select(part.digest, part.id).where(part.project_id == project_id)
        )
        ids = {_short(digest): template_id for digest, template_id in there}
        kept = set(ids.values())
        old = {
            (template_id, document_id)
            for some in batched(not_read, 500)
            for template_id, document_id in session.execute(
                sa.select(use.template_id, use.document_id).where(use.document_id.in_(some))
            )
            if template_id in kept
        }
        session.execute(sa.delete(use).where(use.project_id == project_id))
        shown = np.array(list(ids), dtype=np.uint64)
        new = (
            (ids[number], document_id)
            for document_id, numbers in self._in.items()
            for number in numbers[np.isin(numbers, shown)].tolist()
        )
        for group in batched(chain(old, new), 1000):
            session.execute(
                sa.insert(use),
                [
                    {"template_id": one, "document_id": two, "project_id": project_id}
                    for one, two in group
                ],
            )


def _short(digest: str) -> int:
    return int(digest[:16], 16)


def _meaning_text(clean: CleanDocument, ignored: set[str]) -> str:
    passages = clean.source.passages
    if ignored:
        redacted = clean.redacted
        passages = tuple(
            p
            for p in passages
            if paragraph_digest(
                plain(redacted.text[redacted.from_source(p.start) : redacted.from_source(p.end)])
            )
            not in ignored
        )
        if not passages:
            return ""
    return "\n".join(part.text for part in choose_parts(clean.redacted, passages, MEANING_TOKENS))


def _same_text(reads: Sequence[_Read], found: _Found) -> list[_Read]:
    """Link documents with the same text, and return one of each."""
    firsts: dict[str, _Read] = {}
    for read in reads:
        first = firsts.setdefault(read.print.text_digest, read)
        if first is not read:
            found.add(first.document.id, read.document.id, same_text=True, overlap=1.0)
    return list(firsts.values())


def _same_meaning(
    reads: Sequence[_Read], vectors: Mapping[str, _Vector], across_languages: bool, found: _Found
) -> int:
    rows = [read for read in reads if read.document.id in vectors]
    if len(rows) < 2:
        return 0
    matrix = np.stack([_numbers(vectors[read.document.id].data) for read in rows])
    codes = {language: number for number, language in enumerate({r.language for r in rows})}
    languages = np.array([codes[read.language] for read in rows])
    unknown = codes.get(None, -1)

    def may_match(row: int, others: npt.NDArray[np.int64]) -> npt.NDArray[np.bool_]:
        """The same text in two languages is no copy, unless the user says so."""
        there = languages[others]
        if across_languages or languages[row] == unknown:
            return np.ones(len(others), dtype=np.bool_)
        return np.asarray((there == languages[row]) | (there == unknown), dtype=np.bool_)

    count = 0
    for one, two, meaning in meaning_pairs(matrix, may_match):
        found.add(rows[one].document.id, rows[two].document.id, meaning=min(1.0, meaning))
        count += 1
    return count


def _numbers(data: bytes) -> npt.NDArray[np.float32]:
    return np.frombuffer(data, dtype="<f2").astype(np.float32)


def _store_prints(session: Session, project_id: str, reads: Sequence[_Read]) -> None:
    session.execute(sa.delete(FingerprintRow).where(FingerprintRow.project_id == project_id))
    for group in batched(reads, 500):
        session.execute(
            sa.insert(FingerprintRow),
            [
                {
                    "document_id": read.document.id,
                    "project_id": project_id,
                    "document_version": read.document.version,
                    "word_count": read.print.word_count,
                    "language": read.language,
                    "text_digest": read.print.text_digest,
                    "numbers_digest": read.print.numbers_digest,
                    "negations_digest": read.print.negations_digest,
                    "signature": read.print.signature.astype("<u4").tobytes(),
                }
                for read in group
            ],
        )
    # A document that is gone, or that has the text of another one now, needs no vector.
    there = {read.document.id for read in reads}
    known = session.scalars(
        sa.select(VectorRow.document_id).where(VectorRow.project_id == project_id)
    )
    for some in batched([key for key in known if key not in there], 500):
        session.execute(sa.delete(VectorRow).where(VectorRow.document_id.in_(some)))


# ---- While making groups ----------------------------------------------------------------


class _Known:
    """What the groups need to know about their documents."""

    def __init__(
        self,
        session: Session,
        project_id: str,
        document_ids: Sequence[str],
        usable: Collection[str],
    ) -> None:
        self.prints: dict[str, FingerprintRow] = {}
        self.vectors: dict[str, bytes] = {}
        for some in batched(document_ids, 500):
            query = sa.select(FingerprintRow).where(FingerprintRow.document_id.in_(some))
            self.prints.update({row.document_id: row for row in session.scalars(query)})
            vectors = session.execute(
                sa.select(VectorRow.document_id, VectorRow.data).where(
                    VectorRow.document_id.in_(some)
                )
            )
            self.vectors.update({document_id: data for document_id, data in vectors})
        self.by_hand = set(
            session.scalars(
                sa.select(DuplicateKeepRow.document_id).where(
                    DuplicateKeepRow.project_id == project_id
                )
            )
        )
        self.removed = _removed(session, project_id)
        ready = _ready(project_id, document_ids) | originals.deleted(project_id, document_ids)
        self.candidates = {
            document_id: _candidate(
                document, self.prints[document_id].word_count, usable, self.by_hand
            )
            for document_id, document in ready.items()
        }

    def likeness(
        self, one: str, two: str, pairs: Mapping[tuple[str, str], Pair]
    ) -> tuple[bool, float, float | None]:
        """Same text, share of word groups, and likeness of the meaning, of any two."""
        left, right = self.prints[one], self.prints[two]
        if left.text_digest == right.text_digest:
            return True, 1.0, None
        pair = pairs.get((min(one, two), max(one, two)))
        overlap = pair.overlap if pair else None
        if overlap is None:
            overlap = estimated_likeness(
                np.frombuffer(left.signature, dtype="<u4"),
                np.frombuffer(right.signature, dtype="<u4"),
            )
        meaning = pair.meaning if pair else None
        if meaning is None and one in self.vectors and two in self.vectors:
            left_numbers, right_numbers = _numbers(self.vectors[one]), _numbers(self.vectors[two])
            if len(left_numbers) == len(right_numbers):
                meaning = float(np.dot(left_numbers, right_numbers))
        return False, overlap, meaning


def _write(
    session: Session,
    project_id: str,
    cluster_id: str,
    number: int,
    members: Sequence[str],
    pairs: Mapping[tuple[str, str], Pair],
    known: _Known,
    now: DuplicateSettings,
) -> None:
    """Store one group: which document stays, and how each other one compares with it."""
    present = [known.candidates[m] for m in members if m in known.candidates]
    left = [c for c in present if c.document_id not in known.removed]
    if not present:
        return  # all of them are gone at the source
    kept, because = grouping.choose_keeper(left or present)
    rows, counts = [], Counter[str]()
    for candidate in present:
        document_id = candidate.document_id
        same, overlap, meaning = known.likeness(kept, document_id, pairs)
        look = None
        if document_id in known.removed:
            state = MemberState.REMOVED
        elif document_id == kept:
            state = MemberState.KEEP
        elif document_id in known.by_hand:
            state = MemberState.KEPT_BY_HAND
        else:
            look = None if same else _look(known, kept, document_id, overlap, meaning, now)
            state = MemberState.LOOK if look else MemberState.SUGGESTED
        counts[state] += 1
        rows.append(
            DuplicateMemberRow(
                document_id=document_id,
                project_id=project_id,
                cluster_id=cluster_id,
                state=state,
                look_because=look,
                same_text=same,
                overlap=overlap,
                meaning=meaning,
            )
        )
    one, two, value, scale = _weakest([c.document_id for c in present], kept, pairs, known, now)
    session.add(
        DuplicateClusterRow(
            id=cluster_id,
            project_id=project_id,
            number=number,
            kept_document_id=kept,
            kept_because=because,
            weakest_one_id=one,
            weakest_two_id=two,
            weakest_likeness=value,
            weakest_scale=scale,
            member_count=len(present),
            suggested_count=counts[MemberState.SUGGESTED],
            look_count=counts[MemberState.LOOK],
            removed_count=counts[MemberState.REMOVED],
        )
    )
    session.add_all(rows)
    session.flush()


def _look(
    known: _Known,
    kept: str,
    document_id: str,
    overlap: float,
    meaning: float | None,
    now: DuplicateSettings,
) -> LookReason | None:
    """Why the app must not suggest this removal by itself."""
    near = overlap >= now.near
    if not near and not (now.use_meaning and meaning is not None and meaning >= now.meaning):
        return LookReason.INDIRECT
    one, two = known.prints[kept], known.prints[document_id]
    if one.numbers_digest != two.numbers_digest:
        return LookReason.NUMBERS
    if one.negations_digest != two.negations_digest:
        return LookReason.NEGATIONS
    if names_differ(known.candidates[kept].name, known.candidates[document_id].name):
        return LookReason.VERSIONS
    return None if near else LookReason.MEANING_ONLY


def _weakest(
    members: Sequence[str],
    kept: str,
    pairs: Mapping[tuple[str, str], Pair],
    known: _Known,
    now: DuplicateSettings,
) -> tuple[str, str, float, str]:
    """The two documents of a group that are least alike.

    A group that hangs together by the meaning of its texts is judged by the meaning.
    """
    if len(members) <= grouping.ALL_PAIRS_UP_TO:
        chosen = [(a, b) for place, a in enumerate(members) for b in members[place + 1 :]]
    else:
        chosen = [(min(kept, m), max(kept, m)) for m in members if m != kept]
    alike = {pair: known.likeness(*pair, pairs) for pair in chosen}
    near = grouping.groups(
        Pair(*pair, same, overlap, None)
        for pair, (same, overlap, _) in alike.items()
        if overlap >= now.near
    )
    by_text = len(near) == 1 and len(near[0]) == len(members)
    if by_text or any(not same and meaning is None for same, _, meaning in alike.values()):
        scale, values = "text", {pair: overlap for pair, (_, overlap, _) in alike.items()}
    else:
        scale = "meaning"
        values = {
            pair: 1.0 if same else meaning or 0.0 for pair, (same, _, meaning) in alike.items()
        }
    if not values:
        return kept, kept, 1.0, "text"
    pair = min(values, key=lambda key: (values[key], key))
    return *pair, max(0.0, values[pair]), scale


def _candidate(
    document: Document, word_count: int, usable: Collection[str], by_hand: Collection[str]
) -> Candidate:
    return Candidate(
        document_id=document.id,
        path=document.path,
        name=document.name,
        word_count=word_count,
        modified_at=document.modified_at,
        has_category=document.id in usable,
        kept_by_hand=document.id in by_hand,
    )


def _ready(project_id: str, document_ids: Sequence[str]) -> dict[str, Document]:
    """Those documents that are still there and ready."""
    sources = registry.get(Sources)
    return {
        document.id: document
        for some in batched(document_ids, 200)
        for document in iter_documents(
            sources, DocumentFilter(project_id=project_id, document_ids=some)
        )
    }


# ---- Rows -------------------------------------------------------------------------------


def _pairs(
    session: Session,
    project_id: str,
    members: Sequence[str] | None = None,
    *,
    with_: str | None = None,
) -> list[Pair]:
    """`members` leaves out pairs with anybody else, up to 500. `with_` gives those of one document."""
    row = DuplicatePairRow
    query = sa.select(row.one_id, row.two_id, row.same_text, row.overlap, row.meaning).where(
        row.project_id == project_id
    )
    if members is not None and len(members) <= 500:
        query = query.where(row.one_id.in_(members), row.two_id.in_(members))
    if with_ is not None:
        query = query.where(sa.or_(row.one_id == with_, row.two_id == with_))
    return [Pair(*values) for values in session.execute(query)]


def _hand_over_pairs(session: Session, project_id: str, document_id: str) -> None:
    """Of several documents with the same text, only one was compared with the others. When this one goes,
    the next one with this text takes its pairs."""
    pairs = {
        (pair.two if pair.one == document_id else pair.one): pair
        for pair in _pairs(session, project_id, with_=document_id)
    }
    next_one = min((other for other, pair in pairs.items() if pair.same_text), default=None)
    if next_one is None:
        return
    known = {(pair.one, pair.two) for pair in _pairs(session, project_id, with_=next_one)}
    session.add_all(
        DuplicatePairRow(
            one_id=min(next_one, other),
            two_id=max(next_one, other),
            project_id=project_id,
            same_text=pair.same_text,
            overlap=pair.overlap,
            meaning=pair.meaning,
        )
        for other, pair in pairs.items()
        if other != next_one and (min(next_one, other), max(next_one, other)) not in known
    )
    session.flush()


def _cluster(session: Session, cluster_id: str) -> DuplicateClusterRow:
    row = session.get(DuplicateClusterRow, cluster_id)
    if row is None:
        raise NotFoundError(
            "This group does not exist any more.",
            next_step="Load the list of groups again.",
            code="curation.duplicate_group_not_found",
        )
    return row


def _clusters_of(session: Session, document_ids: Sequence[str]) -> list[str]:
    found: set[str] = set()
    for some in batched(document_ids, 500):
        found.update(
            session.scalars(
                sa.select(DuplicateMemberRow.cluster_id).where(
                    DuplicateMemberRow.document_id.in_(some)
                )
            )
        )
    return sorted(found)


def _removed(session: Session, project_id: str) -> set[str]:
    return set(
        session.scalars(
            sa.select(RemovalRow.document_id).where(
                RemovalRow.project_id == project_id, RemovalRow.undone_at.is_(None)
            )
        )
    )


def _suggested(session: Session, project_id: str) -> Sequence[DuplicateMemberRow]:
    return session.scalars(
        sa.select(DuplicateMemberRow)
        .where(
            DuplicateMemberRow.project_id == project_id,
            DuplicateMemberRow.state == MemberState.SUGGESTED,
        )
        .order_by(DuplicateMemberRow.document_id)
    ).all()


def _state(members: Sequence[DuplicateMemberRow]) -> str:
    content = "\n".join(f"{member.document_id} {member.cluster_id}" for member in members)
    return hashlib.sha256(content.encode()).hexdigest()[:16]


def _log(
    session: Session,
    action: str,
    project_id: str,
    object_id: str,
    details: Mapping[str, Any],
) -> None:
    registry.get(Security).audit.record(
        action, "duplicates", object_id, details, project_id=project_id, session=session
    )

"""Follows the links between documents, datasets and versions, in both directions (REG-3).

What a version was made of never changes, and neither does a frozen dataset. So the links of
a dataset are read once, from the citations of its rows, and kept here with the names of the
documents. A trace then needs no other module, except to say what was deleted since.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import asdict, dataclass, field, replace
from urllib.parse import quote

from sqlalchemy import ColumnElement, Select, distinct, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nx_engine.contracts.datasets import (
    Citation,
    Datasets,
    DatasetsError,
    DatasetVersion,
    VersionNotFoundError,
    VersionState,
)
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.registry import (
    MAX_LIMIT,
    Direction,
    GateDecision,
    InvalidCursorError,
    LinkReport,
    NodeKind,
    Trace,
    TraceEdge,
    TraceGap,
    TraceGroup,
    TraceNode,
    TraceNotFoundError,
    VersionOrigin,
)
from nx_engine.contracts.sources import (
    Document,
    DocumentFilter,
    DocumentState,
    Sources,
    SourcesError,
)
from nx_engine.core.errors import NotAvailableError
from nx_engine.core.types import utc_now
from nx_engine.modules.registry.gates import decision_of, decisions_about
from nx_engine.modules.registry.models import (
    DatasetIndexRow,
    DatasetLinkRow,
    DatasetPartRow,
    DecisionRow,
    LinkCheckRow,
    ScoreRow,
    VersionRow,
)
from nx_engine.modules.registry.ports import Clock, OpenSession, line_names

_log = logging.getLogger(__name__)

_PARTS = (NodeKind.CHUNK, NodeKind.DOCUMENT, NodeKind.FOLDER)
_BATCH = 1000

_Key = tuple[NodeKind, str]


@dataclass(frozen=True, slots=True)
class _Section:
    """All nodes of one kind. ``page`` reads only the part that is shown."""

    kind: NodeKind
    count: int
    page: Callable[[int, int], Sequence[TraceNode]]


@dataclass(slots=True)
class _Part:
    """A folder, document or passage, while the rows of a dataset are counted."""

    key: _Key
    label: str
    parent: str | None = None
    digest: str | None = None
    versions: set[str] = field(default_factory=set)
    rows: int = 0

    def as_row(self, version: DatasetVersion) -> dict[str, object]:
        kind, id = self.key
        parent = self.parent
        if kind is NodeKind.FOLDER:
            id = _folder_id(version.project_id, id)
        elif kind is NodeKind.DOCUMENT and parent is not None:
            parent = _folder_id(version.project_id, parent)
        return {
            "dataset_version_id": version.id,
            "kind": kind,
            "id": id,
            "label": self.label,
            "object_version": ", ".join(sorted(self.versions)) or None,
            "digest": self.digest,
            "parent_id": parent,
            "row_count": self.rows,
        }


def _folder_id(project_id: str, folder: str) -> str:
    """Two projects can both have a folder “/Claims”."""
    return f"{project_id}:{folder}"


def _cited(parts: dict[_Key, _Part], cited: Citation) -> tuple[_Part, _Part, _Part]:
    """The passage of a citation, with its document and folder."""
    chunk = parts.get((NodeKind.CHUNK, cited.chunk_id))
    if chunk is None:
        page = "" if cited.page is None else f", page {cited.page}"
        chunk = _Part(
            (NodeKind.CHUNK, cited.chunk_id),
            f"{cited.document_name}{page}",
            cited.document_id,
            cited.chunk_digest,
        )
        parts[chunk.key] = chunk
    document = parts.get((NodeKind.DOCUMENT, cited.document_id))
    if document is None:
        document = _Part(
            (NodeKind.DOCUMENT, cited.document_id),
            cited.document_name,
            cited.folder,
            cited.document_digest,
        )
        parts[document.key] = document
    folder = parts.get((NodeKind.FOLDER, cited.folder))
    if folder is None:
        folder = parts[(NodeKind.FOLDER, cited.folder)] = _Part(
            (NodeKind.FOLDER, cited.folder), cited.folder
        )
    chunk.versions.add(cited.document_version)
    document.versions.add(cited.document_version)
    return chunk, document, folder


class Lineage:
    def __init__(
        self,
        *,
        session: OpenSession,
        read_session: OpenSession,
        datasets: Datasets,
        sources: Sources,
        projects: Projects,
        clock: Clock = utc_now,
    ) -> None:
        self._session = session
        self._read = read_session
        self._datasets = datasets
        self._sources = sources
        self._projects = projects
        self._clock = clock

    # The links of a dataset

    def ensure(self, dataset_version_ids: Iterable[str]) -> list[TraceGap]:
        """Reads the links of each dataset that is not known yet. Returns what is missing."""
        wanted = list(dict.fromkeys(dataset_version_ids))
        with self._read() as session:
            known = set(session.scalars(select(DatasetIndexRow.dataset_version_id)))
        gaps = []
        for dataset_version_id in wanted:
            if dataset_version_id in known:
                continue
            try:
                self._index(self._datasets.get_version(dataset_version_id))
            except (DatasetsError, NotAvailableError) as error:
                gaps.append(_dataset_gap(dataset_version_id, error.detail))
        return gaps

    def _index(self, version: DatasetVersion) -> None:
        if version.state is not VersionState.FROZEN or version.digest is None:
            return
        parts: dict[_Key, _Part] = {}
        rows, without = 0, 0
        for row in self._datasets.iter_rows(version.id):
            rows += 1
            without += not row.citations
            # A row that cites two passages of one document is still one row of it.
            touched = {part.key: part for cited in row.citations for part in _cited(parts, cited)}
            for part in touched.values():
                part.rows += 1
        try:
            with self._session() as session:
                session.add(
                    DatasetIndexRow(
                        dataset_version_id=version.id,
                        project_id=version.project_id,
                        name=version.dataset_name,
                        number=version.number,
                        digest=version.digest,
                        row_count=rows,
                        rows_without_source=without,
                        teachers=[
                            {
                                "model_id": t.model_id,
                                "name": f"{t.model_id} ({t.provider})",
                                "terms_version": t.terms_version,
                            }
                            for t in version.teachers
                        ],
                        indexed_at=self._clock(),
                    )
                )
                session.flush()
                for batch in itertools.batched(parts.values(), _BATCH):
                    session.execute(
                        insert(DatasetPartRow), [part.as_row(version) for part in batch]
                    )
        except IntegrityError:
            _log.info("The links of the dataset %s were read twice at once.", version.id)

    def _ensure_all(self) -> list[TraceGap]:
        try:
            versions = self._datasets.list_versions()
        except (DatasetsError, NotAvailableError) as error:
            return [_dataset_gap("", error.detail)]
        return self.ensure(v.id for v in versions if v.state is VersionState.FROZEN)

    # Trace

    def trace(
        self,
        id: str,
        direction: Direction,
        *,
        kind: NodeKind | None,
        only: Sequence[NodeKind],
        cursor: str | None,
        limit: int,
    ) -> Trace:
        if not 1 <= limit <= MAX_LIMIT:
            raise ValueError(f"limit must be from 1 to {MAX_LIMIT}")
        gaps: list[TraceGap] = []
        if direction is Direction.FORWARD and kind in (None, NodeKind.TEACHER, *_PARTS):
            gaps += self._ensure_all()
        root = self._find_root(id, kind)
        if direction is Direction.BACKWARD:
            gaps += self.ensure(self._datasets_behind(root))
        with self._read() as session:
            walk = self._walk(session, root, direction)
            sections = [*walk.small_sections(), *self._big_sections(walk)]
            nodes, next_cursor = _page(sections, only, cursor, limit)
            edges = _edges(session, walk, nodes)
            gaps += walk.gaps
        gone = self._deleted_documents([root, *nodes])
        return Trace(
            root=_mark(root, gone),
            direction=direction,
            groups=tuple(TraceGroup(kind=s.kind, count=s.count) for s in sections if s.count),
            nodes=tuple(_mark(node, gone) for node in nodes),
            edges=edges,
            gaps=tuple(dict.fromkeys(gaps)),
            next_cursor=next_cursor,
        )

    def everything(
        self, id: str, direction: Direction, *, kind: NodeKind | None
    ) -> tuple[Trace, Iterator[Sequence[TraceNode]]]:
        """The whole trace, for an export. The first part is a normal trace, and the second
        gives all of its nodes, in batches. It reads each dataset once."""
        first = self.trace(id, direction, kind=kind, only=(), cursor=None, limit=1)
        return first, self._batches(first)

    def _batches(self, first: Trace) -> Iterator[Sequence[TraceNode]]:
        root, direction = first.root, first.direction
        with self._read() as session:
            walk = self._walk(session, root, direction)
            for section in [*walk.small_sections(), *self._big_sections(walk)]:
                if section.kind is NodeKind.ROW:
                    yield from itertools.batched(self._all_rows(walk, walk.row_counts()), _BATCH)
                    continue
                for offset in range(0, section.count, _BATCH):
                    nodes = section.page(offset, _BATCH)
                    gone = self._deleted_documents(nodes)
                    yield [_mark(node, gone) for node in nodes]

    def _walk(self, session: Session, root: TraceNode, direction: Direction) -> _Walk:
        walk = _Walk(
            session, root, direction, self._drafts(root, direction), line_names(self._projects)
        )
        walk.run()
        return walk

    def _find_root(self, id: str, kind: NodeKind | None) -> TraceNode:
        name_of = line_names(self._projects)
        with self._read() as session:
            for wanted in NodeKind if kind is None else (kind,):
                found = _stored_node(session, wanted, id, name_of)
                if found is not None:
                    return found
        if kind in (None, NodeKind.DATASET_VERSION):
            try:
                return _dataset_node(self._datasets.get_version(id))
            except (DatasetsError, NotAvailableError):
                pass
        if kind in (None, NodeKind.DOCUMENT):
            try:
                return _document_node(self._sources.get_document(id))
            except (SourcesError, NotAvailableError):
                pass
        raise TraceNotFoundError(f"Nothing in the registry has a link to {id}.")

    def _datasets_behind(self, root: TraceNode) -> list[str]:
        if root.kind is NodeKind.DATASET_VERSION:
            return [root.id]
        with self._read() as session:
            family = _ancestors(session, _versions_of(session, root, _OWN))
            return [d.dataset_version_id for v in family for d in v.datasets]

    def _drafts(self, root: TraceNode, direction: Direction) -> dict[str, tuple[TraceNode, int]]:
        """Drafts can still change, so their links are asked for each time."""
        if root.kind is not NodeKind.DOCUMENT or direction is not Direction.FORWARD:
            return {}
        try:
            return {
                use.version_id: (
                    TraceNode(
                        kind=NodeKind.DATASET_VERSION,
                        id=use.version_id,
                        label=f"{use.dataset_name}, version {use.number}",
                        screen_path=f"/datasets/versions/{use.version_id}",
                    ),
                    use.row_count,
                )
                for use in self._datasets.document_uses(root.id)
            }
        except (DatasetsError, NotAvailableError):
            return {}

    def _big_sections(self, walk: _Walk) -> list[_Section]:
        """Kinds that can have a million nodes. They are counted and paged in the database."""
        found = []
        rows = walk.row_counts()
        found.append(
            _Section(NodeKind.ROW, sum(rows.values()), lambda o, n: self._rows(walk, rows, o, n))
        )
        for kind in _PARTS:
            query = walk.part_query(kind)
            if query is None:
                continue
            count = walk.session.scalar(select(func.count(distinct(query.subquery().c.id)))) or 0
            found.append(_Section(kind, count, walk.part_page(kind, query)))
        return found

    def _rows(
        self, walk: _Walk, counts: dict[str, int], offset: int, limit: int
    ) -> list[TraceNode]:
        before = 0
        for dataset_version_id, count in counts.items():
            if offset < before + count:
                break
            before += count
            counts = {id: n for id, n in counts.items() if id != dataset_version_id}
        found = self._all_rows(walk, counts)
        return list(itertools.islice(found, offset - before, offset - before + limit))

    def _all_rows(self, walk: _Walk, dataset_version_ids: Iterable[str]) -> Iterator[TraceNode]:
        for dataset_version_id in dataset_version_ids:
            name = walk.datasets[dataset_version_id].label
            try:
                for row in self._datasets.iter_rows(dataset_version_id):
                    if walk.is_from_root(row.citations):
                        walk.rows_in[row.row_id] = dataset_version_id
                        yield TraceNode(
                            kind=NodeKind.ROW,
                            id=row.row_id,
                            label=f"Row {row.position + 1} of {name}",
                            digest=row.content_digest,
                        )
            except (DatasetsError, NotAvailableError) as error:
                # The links that were kept still say how many rows there were.
                walk.gaps.append(
                    TraceGap(
                        kind=NodeKind.DATASET_VERSION,
                        id=dataset_version_id,
                        reason=f"Its rows cannot be read. {error.detail}",
                        is_error=True,
                    )
                )

    def _deleted_documents(self, nodes: Iterable[TraceNode]) -> set[str]:
        ids = tuple({n.id for n in nodes if n.kind is NodeKind.DOCUMENT})
        if not ids:
            return set()
        found: list[Document] = []
        try:
            for batch in itertools.batched(ids, 50):
                filter = DocumentFilter(document_ids=batch, states=())
                found += self._sources.list_documents(filter).items
        except (SourcesError, NotAvailableError):
            return set()  # Nothing is known about them now, and the links are still right.
        return set(ids) - {d.id for d in found if d.state is not DocumentState.DELETED}

    # The daily check

    def check_links(self) -> LinkReport:
        gaps = self._ensure_all()
        with self._read() as session:
            links = session.execute(
                select(
                    DatasetLinkRow.version_id,
                    DatasetLinkRow.dataset_version_id,
                    DatasetLinkRow.digest,
                )
            ).all()
            name_of = line_names(self._projects)
            rows = session.scalars(select(VersionRow)).all()
            names = {row.id: _version_name(row, name_of) for row in rows}
            parents = {row.id: row.parent_version_id for row in rows if row.parent_version_id}
        if not names:  # In a new workspace a part that is not there yet hides nothing.
            gaps = [gap for gap in gaps if gap.id]
        for id, parent in parents.items():
            if parent not in names:
                what = f"The version that {names[id]} was made from"
                gaps.append(_gap(NodeKind.VERSION, id, what))
        gaps += self.ensure(link.dataset_version_id for link in links)
        for link in links:
            gaps += self._check_dataset(
                names[link.version_id], link.dataset_version_id, link.digest
            )
        compared, wrong = self._compare_directions()
        gaps += wrong
        with self._read() as session:
            datasets = session.scalars(select(DatasetIndexRow)).all()
            gaps += [gap for dataset in datasets if (gap := _unsourced(dataset)) is not None]
        report = LinkReport(
            checked_at=self._clock(),
            versions=len(names),
            datasets=len(datasets),
            documents=compared,
            gaps=tuple(dict.fromkeys(gaps)),
        )
        with self._session() as session:
            session.add(
                LinkCheckRow(
                    checked_at=report.checked_at,
                    versions=report.versions,
                    datasets=report.datasets,
                    documents=report.documents,
                    gaps=[asdict(gap) for gap in report.gaps],
                )
            )
        return report

    def last_check(self) -> LinkReport | None:
        with self._read() as session:
            row = session.scalar(select(LinkCheckRow).order_by(LinkCheckRow.id.desc()).limit(1))
            if row is None:
                return None
            return LinkReport(
                checked_at=row.checked_at,
                versions=row.versions,
                datasets=row.datasets,
                documents=row.documents,
                gaps=tuple(TraceGap(**{**gap, "kind": NodeKind(gap["kind"])}) for gap in row.gaps),
            )

    def _check_dataset(self, name: str, dataset_version_id: str, digest: str) -> list[TraceGap]:
        try:
            found = self._datasets.get_version(dataset_version_id)
        except VersionNotFoundError:
            return [_gap(NodeKind.DATASET_VERSION, dataset_version_id, f"A dataset behind {name}")]
        except (DatasetsError, NotAvailableError) as error:
            return [_dataset_gap(dataset_version_id, error.detail)]
        if found.digest is not None and found.digest.removeprefix("sha256:") != digest:
            return [
                _dataset_gap(
                    dataset_version_id,
                    f"{found.dataset_name}, version {found.number}, is not the content that "
                    f"{name} was trained on.",
                )
            ]
        return []

    def _compare_directions(self) -> tuple[int, list[TraceGap]]:
        """The registry counted the rows of each document. ``datasets`` keeps its own count,
        and both must be the same."""
        with self._read() as session:
            parts = session.execute(
                select(
                    DatasetPartRow.id,
                    DatasetPartRow.label,
                    DatasetPartRow.dataset_version_id,
                    DatasetPartRow.row_count,
                )
                .where(DatasetPartRow.kind == NodeKind.DOCUMENT)
                .order_by(DatasetPartRow.id)
            ).all()
        gaps, compared = [], 0
        for document_id, group in itertools.groupby(parts, key=lambda part: part.id):
            compared += 1
            ours = {part.dataset_version_id: part.row_count for part in group}
            try:
                theirs = {
                    use.version_id: use.row_count
                    for use in self._datasets.document_uses(document_id)
                }
            except (DatasetsError, NotAvailableError) as error:
                gaps.append(_dataset_gap("", error.detail))
                break
            for dataset_version_id, count in ours.items():
                if theirs.get(dataset_version_id, 0) != count:
                    label = next(p.label for p in parts if p.id == document_id)
                    gaps.append(
                        TraceGap(
                            kind=NodeKind.DOCUMENT,
                            id=document_id,
                            reason=(
                                f"{count} rows were made from “{label}”, but the dataset now "
                                f"names {theirs.get(dataset_version_id, 0)}."
                            ),
                            is_error=True,
                        )
                    )
        return compared, gaps


class _Walk:
    """One walk from a root, in one direction. The small kinds are in memory."""

    def __init__(
        self,
        session: Session,
        root: TraceNode,
        direction: Direction,
        drafts: dict[str, tuple[TraceNode, int]],
        name_of: Callable[[str], str],
    ) -> None:
        self.session = session
        self.root = root
        self.direction = direction
        self.nodes: dict[_Key, TraceNode] = {}
        self.edges: dict[tuple[_Key, _Key], TraceEdge] = {}
        self.datasets: dict[str, TraceNode] = {}
        self.gaps: list[TraceGap] = []
        self.rows_in: dict[str, str] = {}
        self._drafts = drafts
        self._name_of = name_of
        if root.kind is NodeKind.DATASET_VERSION:
            self.datasets[root.id] = root

    def run(self) -> None:
        if self.direction is Direction.BACKWARD:
            for row in _ancestors(self.session, _versions_of(self.session, self.root, _OWN)):
                self._add_version(row, with_origin=True)
            if self.root.kind is NodeKind.EVALUATION:
                self._add_test_sets()
            for id in list(self.datasets):
                self._add_teachers(id)
                self._note_unsourced(id)
            self._add_decisions()
        else:
            self._forward()

    def _forward(self) -> None:
        if self.root.kind is NodeKind.TEACHER:
            for index in _datasets_by(self.session, self.root.id):
                self._add_edge(self.root, self._add_dataset(index.dataset_version_id))
        if self.root.kind in _PARTS:
            found = self.session.execute(
                select(DatasetPartRow.dataset_version_id, DatasetPartRow.row_count).where(
                    DatasetPartRow.kind == self.root.kind, DatasetPartRow.id == self.root.id
                )
            ).all()
            for id, count in found:
                self._add_dataset(id)
                self._add_edge(self.root, self.datasets[id], count)
            for id, (node, count) in self._drafts.items():
                if id not in self.datasets:
                    self.datasets[id] = self._add(node)
                    self._add_edge(self.root, node, count)
                    self.gaps.append(
                        TraceGap(
                            kind=NodeKind.DATASET_VERSION,
                            id=id,
                            reason=f"{node.label} is a draft, so its passages can still change.",
                            is_error=False,
                        )
                    )
        elif self.root.kind is NodeKind.TEST_SET_VERSION:
            self._add_evaluations(ScoreRow.test_set_version_id == self.root.id)
        elif self.root.kind is NodeKind.EVALUATION:
            self._add_evaluations(ScoreRow.evaluation_id == self.root.id, with_test_sets=False)
        versions = _versions_of(self.session, self.root)
        if self.root.kind is NodeKind.DECISION:
            versions += self._decided_about()
        versions += _versions_with(self.session, list(self.datasets))
        for row in _descendants(self.session, versions):
            self._add_version(row, with_origin=False)

    def _add(self, node: TraceNode) -> TraceNode:
        if self._is_root(node):
            return self.root
        return self.nodes.setdefault((node.kind, node.id), node)

    def _add_edge(self, source: TraceNode, target: TraceNode, rows: int | None = None) -> None:
        self.edges[((source.kind, source.id), (target.kind, target.id))] = TraceEdge(
            source_kind=source.kind,
            source_id=source.id,
            target_kind=target.kind,
            target_id=target.id,
            rows=rows,
        )

    def _is_root(self, node: TraceNode) -> bool:
        return (node.kind, node.id) == (self.root.kind, self.root.id)

    def _known(self, node: TraceNode) -> bool:
        return self._is_root(node) or (node.kind, node.id) in self.nodes

    def _add_dataset(self, id: str) -> TraceNode:
        if id not in self.datasets:
            row = self.session.get(DatasetIndexRow, id)
            node = (
                TraceNode(kind=NodeKind.DATASET_VERSION, id=id, label=id, deleted=True)
                if row is None
                else _index_node(row)
            )
            self.datasets[id] = self._add(node)
        return self.datasets[id]

    def _version(self, row: VersionRow) -> TraceNode:
        return _version_node(row, _version_name(row, self._name_of))

    def _add_version(self, row: VersionRow, *, with_origin: bool) -> None:
        """A version and its run. Backwards also everything that went into the run."""
        name = _version_name(row, self._name_of)
        version, run = _version_node(row, name), _run_node(row, name, self._name_of, self.session)
        if with_origin or not self._is_root(version):
            run = self._add(run)
            if not (with_origin and self._is_root(run)):
                self._add_edge(run, self._add(version))
        base = _base_node(row)
        teachers = [_teacher_node(teacher) for teacher in row.teachers]
        parent = (
            None
            if row.parent_version_id is None
            else self.session.get(VersionRow, row.parent_version_id)
        )
        if row.parent_version_id is not None and parent is None:
            self.gaps.append(
                _gap(NodeKind.VERSION, row.id, f"The version that {name} was made from")
            )
        sources = [base, *teachers, *([] if parent is None else [self._version(parent)])]
        if with_origin:
            for link in row.datasets:
                self._add_edge(self._add_dataset(link.dataset_version_id), run)
            for source in sources:
                self._add_edge(self._add(source), run)
            self._add_evaluations(ScoreRow.version_id == row.id)
            if not row.datasets:
                self.gaps.append(
                    TraceGap(
                        kind=NodeKind.VERSION,
                        id=row.id,
                        reason=f"{name} was imported without a word about its data.",
                        is_error=False,
                    )
                )
            return
        for link in row.datasets:
            if link.dataset_version_id in self.datasets:
                self._add_edge(self.datasets[link.dataset_version_id], run)
        for source in sources:
            if self._known(source):
                self._add_edge(source, run)

    def _add_evaluations(
        self, condition: ColumnElement[bool], *, with_test_sets: bool = True
    ) -> None:
        found = self.session.execute(
            select(ScoreRow.evaluation_id, ScoreRow.test_set_version_id, VersionRow)
            .join(VersionRow, VersionRow.id == ScoreRow.version_id)
            .where(condition)
            .order_by(ScoreRow.id)
        )
        for evaluation_id, test_set_version_id, row in found:
            evaluation = self._add(_evaluation_node(evaluation_id))
            self._add_edge(evaluation, self._version(row))
            if with_test_sets:
                self._add_edge(self._add(_test_set_node(test_set_version_id)), evaluation)

    def _add_test_sets(self) -> None:
        found = select(ScoreRow.test_set_version_id).where(ScoreRow.evaluation_id == self.root.id)
        for id in self.session.scalars(found.distinct()):
            self._add_edge(self._add(_test_set_node(id)), self.root)

    def _add_teachers(self, dataset_version_id: str) -> None:
        index = self.session.get(DatasetIndexRow, dataset_version_id)
        for teacher in [] if index is None else index.teachers:
            self._add_edge(self._add(_teacher_node(teacher)), self.datasets[dataset_version_id])

    def _add_decisions(self) -> None:
        """Who decided about the versions, the datasets and the teachers (REG-3)."""
        kinds = (NodeKind.VERSION, NodeKind.DATASET_VERSION, NodeKind.TEACHER)
        about = {node.id: node for node in [self.root, *self.nodes.values()] if node.kind in kinds}
        for id, node in about.items():
            for decision in decisions_about(self.session, id):
                self._add_edge(self._add(_decision_node(decision)), node)

    def _decided_about(self) -> list[VersionRow]:
        """Forward from a decision: the versions and datasets that it was about."""
        row = self.session.get(DecisionRow, self.root.id)
        subjects = () if row is None else decision_of(row).request.subjects
        ids = [subject.id for subject in subjects]
        found = _all(self.session, select(VersionRow).where(VersionRow.id.in_(ids)))
        for version in found:
            self._add_edge(self.root, self._add(self._version(version)))
        for index in (self.session.get(DatasetIndexRow, id) for id in ids):
            if index is not None:
                self._add_edge(self.root, self._add_dataset(index.dataset_version_id))
        return found

    def _note_unsourced(self, dataset_version_id: str) -> None:
        row = self.session.get(DatasetIndexRow, dataset_version_id)
        gap = None if row is None else _unsourced(row)
        if gap is not None:
            self.gaps.append(gap)

    # Sections

    def small_sections(self) -> list[_Section]:
        order = (
            NodeKind.VERSION,
            NodeKind.RUN,
            NodeKind.DECISION,
            NodeKind.EVALUATION,
            NodeKind.TEST_SET_VERSION,
            NodeKind.BASE_MODEL,
            NodeKind.TEACHER,
            NodeKind.DATASET_VERSION,
        )
        kinds = order if self.direction is Direction.BACKWARD else reversed(order)
        sections = []
        for kind in kinds:
            nodes = [node for key, node in self.nodes.items() if key[0] is kind]
            sections.append(_Section(kind, len(nodes), _slice_of(nodes)))
        return sections

    def row_counts(self) -> dict[str, int]:
        """How many rows of each dataset belong to the trace."""
        if self.root.kind in _PARTS:
            if self.direction is Direction.BACKWARD:
                return {}
            return {
                edge.target_id: edge.rows or 0
                for (source, _), edge in self.edges.items()
                if source == (self.root.kind, self.root.id)
            }
        if self.direction is Direction.FORWARD:
            return {}
        rows = select(DatasetIndexRow.dataset_version_id, DatasetIndexRow.row_count).where(
            DatasetIndexRow.dataset_version_id.in_(list(self.datasets))
        )
        return {id: count for id, count in self.session.execute(rows)}

    def is_from_root(self, citations: Iterable[Citation]) -> bool:
        if self.root.kind not in _PARTS:
            return True
        field = {
            NodeKind.CHUNK: "chunk_id",
            NodeKind.DOCUMENT: "document_id",
            NodeKind.FOLDER: "folder",
        }[self.root.kind]
        wanted = self.root.label if self.root.kind is NodeKind.FOLDER else self.root.id
        return any(getattr(citation, field) == wanted for citation in citations)

    def part_query(self, kind: NodeKind) -> Select[DatasetPartRow] | None:
        """The passages, documents or folders of this trace."""
        part = DatasetPartRow
        query = select(part).where(part.kind == kind)
        if self.root.kind not in _PARTS:
            if self.direction is Direction.FORWARD:
                return None
            return query.where(part.dataset_version_id.in_(list(self.datasets)))
        ranks = (NodeKind.FOLDER, NodeKind.DOCUMENT, NodeKind.CHUNK)
        ahead = ranks.index(kind) > ranks.index(self.root.kind)
        if kind is self.root.kind or ahead is (self.direction is Direction.BACKWARD):
            return None
        if ahead:
            inside = select(part.id).where(part.parent_id == self.root.id)
            if ranks.index(kind) - ranks.index(self.root.kind) == 2:
                inside = select(part.id).where(part.parent_id.in_(inside))
            return query.where(part.id.in_(inside))
        above = select(part.parent_id).where(part.kind == self.root.kind, part.id == self.root.id)
        if ranks.index(self.root.kind) - ranks.index(kind) == 2:
            above = select(part.parent_id).where(part.kind == NodeKind.DOCUMENT, part.id.in_(above))
        return query.where(part.id.in_(above))

    def part_page(
        self, kind: NodeKind, query: Select[DatasetPartRow]
    ) -> Callable[[int, int], Sequence[TraceNode]]:
        def page(offset: int, limit: int) -> list[TraceNode]:
            found = query.subquery().c
            rows = self.session.execute(
                select(
                    found.id,
                    func.max(found.label),
                    func.max(found.object_version),
                    func.max(found.digest),
                )
                .group_by(found.id)
                .order_by(func.max(found.label), found.id)
                .offset(offset)
                .limit(limit)
            )
            return [
                TraceNode(kind=kind, id=id, label=label, object_version=version, digest=digest)
                for id, label, version, digest in rows
            ]

        return page


# Walking over versions

_OWN = (NodeKind.VERSION, NodeKind.RUN)
"""Only these have versions behind them. All other kinds have versions only ahead."""


def _versions_of(
    session: Session, root: TraceNode, kinds: Sequence[NodeKind] = tuple(NodeKind)
) -> list[VersionRow]:
    """The versions that a node belongs to directly."""
    v = VersionRow
    if root.kind not in kinds:
        return []
    if root.kind is NodeKind.VERSION:
        return _all(session, select(v).where(v.id == root.id))
    if root.kind is NodeKind.RUN:
        return _all(session, select(v).where(v.run_id == root.id))
    if root.kind is NodeKind.DATASET_VERSION:
        return _versions_with(session, [root.id])
    if root.kind is NodeKind.BASE_MODEL:
        return _all(session, select(v).where(v.base_model_id == root.id))
    if root.kind is NodeKind.TEACHER:
        rows = _all(session, select(v))
        return [row for row in rows if any(t["model_id"] == root.id for t in row.teachers)]
    if root.kind in (NodeKind.EVALUATION, NodeKind.TEST_SET_VERSION):
        column = (
            ScoreRow.evaluation_id
            if root.kind is NodeKind.EVALUATION
            else ScoreRow.test_set_version_id
        )
        return _all(
            session, select(v).where(v.id.in_(select(ScoreRow.version_id).where(column == root.id)))
        )
    return []


def _versions_with(session: Session, dataset_version_ids: Sequence[str]) -> list[VersionRow]:
    links = select(DatasetLinkRow.version_id).where(
        DatasetLinkRow.dataset_version_id.in_(list(dataset_version_ids))
    )
    return _all(session, select(VersionRow).where(VersionRow.id.in_(links)))


def _datasets_by(session: Session, teacher_id: str) -> list[DatasetIndexRow]:
    rows = session.scalars(select(DatasetIndexRow)).all()
    return [row for row in rows if any(t["model_id"] == teacher_id for t in row.teachers)]


def _ancestors(session: Session, versions: Sequence[VersionRow]) -> list[VersionRow]:
    """These versions and every version they were made from."""
    found = {row.id: row for row in versions}
    waiting = list(versions)
    while waiting:
        parent_id = waiting.pop().parent_version_id
        if parent_id is None or parent_id in found:
            continue
        parent = session.get(VersionRow, parent_id)
        if parent is not None:
            found[parent.id] = parent
            waiting.append(parent)
    return list(found.values())


def _descendants(session: Session, versions: Sequence[VersionRow]) -> list[VersionRow]:
    """These versions and every version that was made from them."""
    found = {row.id: row for row in versions}
    waiting = [row.id for row in versions]
    while waiting:
        children = _all(
            session, select(VersionRow).where(VersionRow.parent_version_id.in_(waiting))
        )
        fresh = [row for row in children if row.id not in found]
        found.update({row.id: row for row in fresh})
        waiting = [row.id for row in fresh]
    return list(found.values())


def _all(session: Session, query: Select[VersionRow]) -> list[VersionRow]:
    return list(session.scalars(query.order_by(VersionRow.id)))


# Nodes


def _stored_node(
    session: Session, kind: NodeKind, id: str, name_of: Callable[[str], str]
) -> TraceNode | None:
    v = VersionRow
    if kind is NodeKind.VERSION:
        row = session.get(v, id)
        return None if row is None else _version_node(row, _version_name(row, name_of))
    if kind is NodeKind.RUN:
        row = session.scalar(select(v).where(v.run_id == id))
        if row is None:
            return None
        return _run_node(row, _version_name(row, name_of), name_of, session)
    if kind is NodeKind.BASE_MODEL:
        row = session.scalar(select(v).where(v.base_model_id == id).limit(1))
        return None if row is None else _base_node(row)
    if kind is NodeKind.TEACHER:
        for teachers in (
            *session.scalars(select(v.teachers)),
            *session.scalars(select(DatasetIndexRow.teachers)),
        ):
            for teacher in teachers:
                if teacher["model_id"] == id:
                    return _teacher_node(teacher)
    if kind is NodeKind.DATASET_VERSION:
        index = session.get(DatasetIndexRow, id)
        return None if index is None else _index_node(index)
    if kind in _PARTS:
        part = session.scalar(
            select(DatasetPartRow)
            .where(DatasetPartRow.kind == kind, DatasetPartRow.id == id)
            .limit(1)
        )
        if part is not None:
            return TraceNode(
                kind=kind,
                id=id,
                label=part.label,
                digest=part.digest,
                object_version=part.object_version,
            )
    if kind is NodeKind.DECISION:
        decision = session.get(DecisionRow, id)
        return None if decision is None else _decision_node(decision_of(decision))
    if kind is NodeKind.EVALUATION and _has_score(session, ScoreRow.evaluation_id == id):
        return _evaluation_node(id)
    if kind is NodeKind.TEST_SET_VERSION and _has_score(
        session, ScoreRow.test_set_version_id == id
    ):
        return _test_set_node(id)
    return None


def _has_score(session: Session, condition: ColumnElement[bool]) -> bool:
    return session.scalar(select(ScoreRow.id).where(condition).limit(1)) is not None


def _evaluation_node(id: str) -> TraceNode:
    return TraceNode(kind=NodeKind.EVALUATION, id=id, label="Evaluation")


def _test_set_node(id: str) -> TraceNode:
    return TraceNode(kind=NodeKind.TEST_SET_VERSION, id=id, label="Test set version")


def _decision_node(decision: GateDecision) -> TraceNode:
    done = "approved" if decision.is_approved else "refused"
    return TraceNode(
        kind=NodeKind.DECISION,
        id=decision.id,
        label=f"{decision.request.title}: {done} by {decision.decided_by.name} "
        f"on {decision.decided_at:%Y-%m-%d}",
        screen_path=f"/registry/gates/{decision.gate_id}",
    )


def _version_name(row: VersionRow, name_of: Callable[[str], str]) -> str:
    return f"{name_of(row.line_id)}, v{row.number}"


def _version_node(row: VersionRow, name: str) -> TraceNode:
    return TraceNode(
        kind=NodeKind.VERSION,
        id=row.id,
        label=name,
        screen_path=f"/registry/versions/{row.id}",
    )


def _run_node(
    row: VersionRow, name: str, name_of: Callable[[str], str], session: Session
) -> TraceNode:
    if row.origin == VersionOrigin.BUILD:
        original = session.get(VersionRow, row.parent_version_id)
        of = name if original is None else _version_name(original, name_of)
        path = f"/registry/versions/{row.parent_version_id}"
        return TraceNode(kind=NodeKind.RUN, id=row.run_id, label=f"Build of {of}", screen_path=path)
    what = "Import" if row.origin == VersionOrigin.IMPORT else "Training run"
    return TraceNode(kind=NodeKind.RUN, id=row.run_id, label=f"{what} of {name}")


def _base_node(row: VersionRow) -> TraceNode:
    return TraceNode(
        kind=NodeKind.BASE_MODEL,
        id=row.base_model_id,
        label=row.base_name,
        digest=row.base_digest,
        object_version=row.base_revision,
        screen_path=f"/catalogue/models/{quote(row.base_model_id, safe='')}",
    )


def _teacher_node(teacher: dict[str, str | None]) -> TraceNode:
    return TraceNode(
        kind=NodeKind.TEACHER,
        id=str(teacher["model_id"]),
        label=str(teacher["name"]),
        object_version=teacher.get("terms_version"),
    )


def _index_node(row: DatasetIndexRow) -> TraceNode:
    return TraceNode(
        kind=NodeKind.DATASET_VERSION,
        id=row.dataset_version_id,
        label=f"{row.name}, version {row.number}",
        digest=row.digest,
        screen_path=f"/datasets/versions/{row.dataset_version_id}",
    )


def _dataset_node(version: DatasetVersion) -> TraceNode:
    return TraceNode(
        kind=NodeKind.DATASET_VERSION,
        id=version.id,
        label=f"{version.dataset_name}, version {version.number}",
        digest=version.digest,
        screen_path=f"/datasets/versions/{version.id}",
    )


def _document_node(document: Document) -> TraceNode:
    return TraceNode(
        kind=NodeKind.DOCUMENT,
        id=document.id,
        label=document.name,
        digest=document.digest,
        object_version=str(document.version),
    )


def _mark(node: TraceNode, gone: set[str]) -> TraceNode:
    is_gone = node.kind is NodeKind.DOCUMENT and node.id in gone
    return replace(node, deleted=True) if is_gone else node


# Gaps


def _gap(kind: NodeKind, id: str, what: str) -> TraceGap:
    return TraceGap(kind=kind, id=id, reason=f"{what} cannot be found.", is_error=True)


def _dataset_gap(dataset_version_id: str, reason: str) -> TraceGap:
    return TraceGap(
        kind=NodeKind.DATASET_VERSION, id=dataset_version_id, reason=reason, is_error=True
    )


def _unsourced(row: DatasetIndexRow) -> TraceGap | None:
    if row.rows_without_source == 0:
        return None
    name = f"{row.name}, version {row.number}"
    reason = (
        f"{name} names no source document for any of its {row.row_count} rows, so the trace "
        "ends there."
        if row.rows_without_source == row.row_count
        else f"{row.rows_without_source} of {row.row_count} rows of {name} name no source document."
    )
    return TraceGap(
        kind=NodeKind.DATASET_VERSION, id=row.dataset_version_id, reason=reason, is_error=False
    )


# Pages


def _slice_of(nodes: Sequence[TraceNode]) -> Callable[[int, int], Sequence[TraceNode]]:
    return lambda offset, limit: nodes[offset : offset + limit]


def _page(
    sections: Sequence[_Section], only: Sequence[NodeKind], cursor: str | None, limit: int
) -> tuple[list[TraceNode], str | None]:
    """The cursor counts over all shown sections, one after the other."""
    if cursor is not None and not (cursor.isascii() and cursor.isdigit() and len(cursor) <= 12):
        raise InvalidCursorError("This place in the list is not valid.")
    start = offset = int(cursor or 0)
    shown = [s for s in sections if s.count and (not only or s.kind in only)]
    nodes: list[TraceNode] = []
    for section in shown:
        if offset >= section.count:
            offset -= section.count
            continue
        nodes += section.page(offset, limit - len(nodes))
        offset = 0
        if len(nodes) >= limit:
            break
    end = start + len(nodes)
    total = sum(section.count for section in shown)
    return nodes, str(end) if nodes and end < total else None


def _edges(session: Session, walk: _Walk, nodes: Sequence[TraceNode]) -> tuple[TraceEdge, ...]:
    """All edges between the small kinds, and one edge from each folder, document, passage
    and row on this page to every dataset version it went into."""
    edges = list(walk.edges.values())
    parts = [node for node in nodes if node.kind in _PARTS]
    if parts:
        p = DatasetPartRow
        found = session.execute(
            select(p.kind, p.id, p.dataset_version_id, p.row_count).where(
                p.id.in_([node.id for node in parts]),
                p.kind.in_({node.kind.value for node in parts}),
                p.dataset_version_id.in_(list(walk.datasets)),
            )
        )
        edges += [
            TraceEdge(
                source_kind=NodeKind(kind),
                source_id=id,
                target_kind=NodeKind.DATASET_VERSION,
                target_id=dataset_version_id,
                rows=count,
            )
            for kind, id, dataset_version_id, count in found
        ]
    edges += [
        TraceEdge(
            source_kind=NodeKind.ROW,
            source_id=node.id,
            target_kind=NodeKind.DATASET_VERSION,
            target_id=walk.rows_in[node.id],
            rows=1,
        )
        for node in nodes
        if node.kind is NodeKind.ROW
    ]
    return tuple(edges)

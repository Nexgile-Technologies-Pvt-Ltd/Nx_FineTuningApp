"""Finds what a change is about: the model lines, datasets and routes that use the model."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace

from nx_engine.contracts import router
from nx_engine.contracts.catalogue import LicenceDecision, ModelEntry, Purpose
from nx_engine.contracts.datasets import Datasets, DatasetVersion
from nx_engine.contracts.projects import ModelLine, Projects, ProjectsError
from nx_engine.contracts.registry import Registry
from nx_engine.contracts.router import Router
from nx_engine.modules.catalogue.records import Use
from nx_engine.modules.catalogue.updates.records import Affected, ItemKind
from nx_engine.modules.catalogue.updates.terms import ChangeKind, Difference, Terms, put

type Ask = Callable[[ModelEntry, Purpose, str | None, str | None], LicenceDecision]
"""The gate for one entry, a purpose, a project and a line."""


class Reach:
    def __init__(
        self,
        *,
        uses: Callable[[], Sequence[Use]],
        chain: Callable[[str], Sequence[ModelEntry] | None],
        ask: Ask,
        projects: Projects,
        versions: Callable[[], Registry | None],
        datasets: Callable[[], Datasets | None],
        routes: Callable[[], Router | None],
    ) -> None:
        self._uses = uses
        self._chain = chain
        self._ask = ask
        self._projects = projects
        self._versions = versions
        self._datasets = datasets
        self._routes = routes

    def of(self, change: Difference) -> list[Affected]:
        found = [*self._lines(change), *self._live(change)]
        if change.kind is ChangeKind.TERMS:
            found += self._made_with(change)
        order = {kind: number for number, kind in enumerate(ItemKind)}
        return sorted(
            found, key=lambda one: (order[one.kind], one.subject_name, one.subject_id, one.purpose)
        )

    def lines_with(self, model_id: str) -> list[ModelLine]:
        """The lines that use a model now, for a model that is switched off soon."""
        lines: dict[str, ModelLine] = {}
        for line, _, _ in self._line_uses({model_id}):
            lines.setdefault(line.id, line)
        return sorted(lines.values(), key=lambda line: (line.name, line.id))

    # --- lines ---------------------------------------------------------------

    def _lines(self, change: Difference) -> Iterable[Affected]:
        """One for each line, model and purpose, however often the line used it."""
        found: dict[tuple[str, str, Purpose], Affected] = {}
        for line, root, use in self._line_uses(set(change.model_ids)):
            key = (line.id, root.id, use.purpose)
            known = found.get(key)
            if known is not None and known.last_used_at and known.last_used_at >= use.last_used_at:
                continue
            found[key] = self._judged(
                change,
                root,
                Affected(
                    kind=ItemKind.LINE,
                    subject_id=line.id,
                    subject_name=line.name,
                    line_id=line.id,
                    project_id=line.project_id,
                    model_id=root.id,
                    purpose=use.purpose,
                    last_used_at=use.last_used_at,
                ),
            )
        return found.values()

    def _line_uses(self, model_ids: set[str]) -> Iterable[tuple[ModelLine, ModelEntry, Use]]:
        """Each use of one of these models, or of a version that is built on one."""
        for use in [*self._uses(), *self._built_on(model_ids)]:
            root = self._root(use.model_id, model_ids)
            line = self._line(use.line_id) if root else None
            if root is not None and line is not None:
                yield line, root, use

    def _built_on(self, model_ids: set[str]) -> Iterable[Use]:
        """Versions that came into the app without a run of ours, such as an import."""
        versions = self._versions()
        if versions is None:
            return
        for project in self._projects.list_projects():
            for line in self._projects.list_lines(project.id):
                cursor: str | None = None
                while True:
                    page = versions.list_versions(line.id, cursor=cursor)
                    for version in page.items:
                        if version.base.model_id in model_ids:
                            yield Use(
                                line_id=line.id,
                                project_id=line.project_id,
                                model_id=version.base.model_id,
                                purpose=Purpose.BASE,
                                last_used_at=version.registered_at,
                            )
                    cursor = page.next_cursor
                    if cursor is None:
                        break

    def _line(self, line_id: str) -> ModelLine | None:
        """None for a line that was deleted or archived: nobody has to act for it."""
        try:
            line = self._projects.get_line(line_id)
            archived = line.is_archived or self._projects.get(line.project_id).is_archived
        except ProjectsError:
            return None
        return None if archived else line

    # --- datasets ------------------------------------------------------------

    def _made_with(self, change: Difference) -> Iterable[Affected]:
        """Dataset versions with rows that the model wrote or helped to write."""
        datasets = self._datasets()
        if datasets is None:
            return
        for version in datasets.list_versions():
            if version.sample_data:
                continue
            versions_of_terms: dict[str, set[str]] = {}
            for teacher in version.teachers:
                root = self._root(teacher.model_id, set(change.model_ids))
                if root is not None:
                    known = versions_of_terms.setdefault(root.id, set())
                    known.add(teacher.terms_version or "unknown")
            for model_id, terms in sorted(versions_of_terms.items()):
                yield self._judged(
                    change, self._entry(model_id), _dataset(version, model_id, terms)
                )

    # --- routes --------------------------------------------------------------

    def _live(self, change: Difference) -> Iterable[Affected]:
        """The models that the router can send requests to."""
        routes = self._routes()
        if routes is None:
            return
        for target in routes.list_targets():
            name = target.model_id or target.version_id
            root = self._root(name, set(change.model_ids)) if name else None
            if root is None:
                continue
            line = self._line(target.line_id) if target.line_id else None
            yield self._judged(
                change,
                root,
                Affected(
                    kind=ItemKind.ROUTE,
                    subject_id=target.id,
                    subject_name=target.name,
                    line_id=target.line_id,
                    project_id=line.project_id if line else None,
                    model_id=root.id,
                    purpose=(
                        Purpose.JUDGE_REPORTING
                        if target.kind is router.ModelKind.FRONTIER
                        else Purpose.BASE
                    ),
                ),
            )

    # --- helpers -------------------------------------------------------------

    def _root(self, name: str, model_ids: set[str]) -> ModelEntry | None:
        """The model with the change, when `name` is it or is built on it."""
        chain = self._chain(name) or ()
        return next((entry for entry in chain if entry.id in model_ids), None)

    def _entry(self, model_id: str) -> ModelEntry:
        chain = self._chain(model_id)
        assert chain is not None
        return chain[0]

    def _judged(self, change: Difference, root: ModelEntry, found: Affected) -> Affected:
        """What the gate says about a new use, with the terms before and after the change."""
        if change.kind is not ChangeKind.TERMS:
            return found

        def ask(terms: Terms) -> LicenceDecision:
            return self._ask(put(root, terms), found.purpose, found.project_id, found.line_id)

        return replace(found, before=ask(change.before).code, after=ask(change.after).code)


def _dataset(version: DatasetVersion, model_id: str, terms: set[str]) -> Affected:
    return Affected(
        kind=ItemKind.DATASET,
        subject_id=version.id,
        subject_name=f"{version.dataset_name}, version {version.number}",
        line_id=version.line_id,
        project_id=version.project_id,
        model_id=model_id,
        purpose=Purpose.TEACHER,
        terms_version=", ".join(sorted(terms)),
        last_used_at=version.created_at,
    )

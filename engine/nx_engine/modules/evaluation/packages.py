"""The graders that a customer added to a project as packages (EVL-14).

A version of a package never changes, and a test set names one version. So a new version changes
no old result, and a test set gets it only when somebody chooses it there.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from typing import Any

from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from nx_engine.contracts.evaluation import EvaluationError
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Audit, AuditCategory
from nx_engine.core.ids import new_id
from nx_engine.modules.evaluation.cases import GraderConfig
from nx_engine.modules.evaluation.graders.base import GraderKind, GraderSettingsError, Setting
from nx_engine.modules.evaluation.graders.package import (
    PREFIX,
    GraderPackage,
    GraderPackageError,
    check_package,
    kind_of,
    read_package,
)
from nx_engine.modules.evaluation.graders.sandbox import Sandbox
from nx_engine.modules.evaluation.models import (
    GraderPackageRow,
    TestSetRow,
    TestSetVersionRow,
)
from nx_engine.modules.evaluation.testsets import SessionFactory

_SETTINGS: TypeAdapter[tuple[Setting, ...]] = TypeAdapter(tuple[Setting, ...])


class PackageNotFoundError(EvaluationError):
    code = "evaluation.grader_package_not_found"
    status = 404
    next_step = "Add the package to this project, or choose another grader."


class PackageInUseError(EvaluationError):
    code = "evaluation.grader_package_in_use"
    status = 409
    next_step = "Keep it. A version that nothing uses any more does no harm."


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredPackage:
    """One version of an own grader, without its code."""

    id: str
    project_id: str
    name: str
    version: str
    title: str
    description: str
    digest: str
    examples: int
    """So many examples ran with the right result when it was added."""
    created_at: datetime
    newest: bool
    """No version of this grader was added later."""
    used_by: tuple[str, ...]
    """The names of the test sets that use it, in any of their versions."""


class GraderPackages:
    def __init__(
        self,
        session: SessionFactory,
        audit: Audit,
        *,
        read: SessionFactory,
        projects: Projects,
        sandbox: Sandbox,
        clock: Callable[[], datetime],
    ) -> None:
        self._session = session
        self._read = read
        self._audit = audit
        self._projects = projects
        self._sandbox = sandbox
        self._clock = clock
        self._known: dict[str, tuple[str, GraderPackage]] = {}
        """By ID: the project and the package. A version never changes, so it stays right."""

    def add(self, project_id: str, content: bytes) -> StoredPackage:
        """Reads the ZIP file, runs its examples and stores it. The same package again gives the
        one that is there."""
        self._projects.get(project_id)
        package, examples = read_package(content)
        if there := self._version(project_id, package):
            return there
        try:
            check_package(package, examples, self._sandbox)
        except GraderSettingsError as problem:
            raise GraderPackageError(str(problem)) from None
        row = GraderPackageRow(
            id=new_id(),
            project_id=project_id,
            name=package.name,
            version=package.version,
            title=package.title,
            description=package.description,
            digest=package.digest,
            code=package.code,
            settings=[asdict(setting) for setting in package.settings],
            data=dict(package.data),
            examples=package.examples,
            content=content,
            created_at=self._clock(),
        )
        try:
            with self._session() as db:
                db.add(row)
                db.flush()
                self._audit.record(
                    "evaluation.grader_package_added",
                    "grader_package",
                    row.id,
                    {"name": row.name, "version": row.version, "digest": row.digest},
                    category=AuditCategory.TEST,
                    session=db,
                )
                return _stored(row, newest=True)
        except IntegrityError:
            # Somebody added the same version at the same moment.
            if there := self._version(project_id, package):
                return there
            raise

    def _version(self, project_id: str, package: GraderPackage) -> StoredPackage | None:
        for one in self.of_project(project_id):
            if (one.name, one.version) == (package.name, package.version):
                if one.digest == package.digest:
                    return one
                raise GraderPackageError(
                    f"This project has another package with the name {package.name} and the "
                    f"version {package.version}. Old results rest on it, so it stays as it is.",
                    next_step="Give the changed package a new version in “grader.json”.",
                )
        return None

    def of_project(self, project_id: str) -> list[StoredPackage]:
        """The newest first."""
        with self._read() as db:
            rows = db.scalars(
                select(GraderPackageRow)
                .where(GraderPackageRow.project_id == project_id)
                .order_by(GraderPackageRow.id.desc())
            ).all()
            used = self._used(db) if rows else {}
        found: list[StoredPackage] = []
        seen: set[str] = set()
        for row in rows:
            newest = row.name not in seen
            seen.add(row.name)
            found.append(_stored(row, newest=newest, used_by=used.get(row.id, ())))
        return found

    def remove(self, package_id: str) -> None:
        """Only while no test set uses it, because old results have to stay readable."""
        project_id, package = self._load(package_id)
        self._projects.get(project_id)
        with self._session() as db:
            used = self._used(db).get(package_id)
            if used:
                raise PackageInUseError(
                    f"{package.title} {package.version} is part of these test sets: "
                    f"{', '.join(used)}."
                )
            db.delete(db.get_one(GraderPackageRow, package_id))
            self._audit.record(
                "evaluation.grader_package_removed",
                "grader_package",
                package_id,
                {"name": package.name, "version": package.version, "digest": package.digest},
                category=AuditCategory.TEST,
                session=db,
            )
        self._known.pop(package_id, None)

    # --- In a test set ---

    def find(self, package_id: str) -> GraderPackage:
        return self._load(package_id)[1]

    def kinds(self, project_id: str) -> list[GraderKind]:
        """Every version as one more kind of grader, the newest first."""
        stored = self.of_project(project_id)
        newest = {one.name: one.id for one in stored if one.newest}
        return [kind_of(one.id, self.find(one.id), newest[one.name]) for one in stored]

    def named(self, graders: Sequence[GraderConfig], project_id: str) -> list[GraderConfig]:
        """The same graders. One from a package gets the name of its version, when it has none.
        Raises PackageNotFoundError for a package of another project."""
        return [self._named(grader, project_id) for grader in graders]

    def files_of(self, graders: Sequence[GraderConfig]) -> dict[str, bytes]:
        """The ZIP file of every package among these graders, by its kind."""
        wanted = [one.kind for one in graders if one.kind.startswith(PREFIX)]
        if not wanted:
            return {}
        with self._read() as db:
            rows = db.execute(
                select(GraderPackageRow.id, GraderPackageRow.content).where(
                    GraderPackageRow.id.in_([kind.removeprefix(PREFIX) for kind in wanted])
                )
            )
            return {f"{PREFIX}{package_id}": content for package_id, content in rows if content}

    def _named(self, grader: GraderConfig, project_id: str) -> GraderConfig:
        if not grader.kind.startswith(PREFIX):
            return grader
        owner, package = self._load(grader.kind.removeprefix(PREFIX))
        if owner != project_id:
            raise PackageNotFoundError("This grader belongs to another project.")
        return grader if grader.name else replace(grader, name=f"{package.title} {package.version}")

    def _load(self, package_id: str) -> tuple[str, GraderPackage]:
        if known := self._known.get(package_id):
            return known
        with self._read() as db:
            row = db.get(GraderPackageRow, package_id)
        if row is None:
            raise PackageNotFoundError(f"There is no grader package with the ID {package_id}.")
        package = GraderPackage(
            name=row.name,
            version=row.version,
            title=row.title,
            description=row.description,
            code=row.code,
            digest=row.digest,
            settings=_SETTINGS.validate_python(row.settings),
            data=row.data,
            examples=row.examples,
        )
        self._known[package_id] = (row.project_id, package)
        return self._known[package_id]

    @staticmethod
    def _used(db: Any) -> Mapping[str, tuple[str, ...]]:
        """By the ID of a package: the test sets with it."""
        found: dict[str, dict[str, None]] = {}
        rows = db.execute(
            select(TestSetRow.name, TestSetVersionRow.graders).join(
                TestSetVersionRow, TestSetVersionRow.test_set_id == TestSetRow.id
            )
        )
        for name, graders in rows:
            for grader in graders:
                if str(grader["kind"]).startswith(PREFIX):
                    found.setdefault(grader["kind"].removeprefix(PREFIX), {})[name] = None
        return {package_id: tuple(names) for package_id, names in found.items()}


def _stored(row: GraderPackageRow, *, newest: bool, used_by: tuple[str, ...] = ()) -> StoredPackage:
    return StoredPackage(
        id=row.id,
        project_id=row.project_id,
        name=row.name,
        version=row.version,
        title=row.title,
        description=row.description,
        digest=row.digest,
        examples=row.examples,
        created_at=row.created_at,
        newest=newest,
        used_by=used_by,
    )

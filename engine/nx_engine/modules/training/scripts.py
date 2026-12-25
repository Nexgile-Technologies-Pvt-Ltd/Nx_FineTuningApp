"""Custom training scripts of a project (TRN-16): the packages, the known security holes of
their dependencies, and the admin's rule for them.

The engine keeps each package unpacked, once for each digest, and copies it into the folder of
each run that uses it. The worker checks it again and runs it in its box
(`workers/trainer/nx_trainer/script/`).
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import threading
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote

import httpx
import sqlalchemy as sa

from nx_engine.contracts.security import AuditCategory, AuditResult, EgressPurpose, Security
from nx_engine.contracts.training import (
    ON_A_SERVER,
    SCRIPT_FOLDER,
    RunFolder,
    RunSpec,
    ScriptRef,
    TargetKind,
    TrainingError,
    check_package,
    package_digest,
    package_name,
    unpack_package,
)
from nx_engine.core import db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .models import ScriptRow, ScriptRuleRow

RULE_ID = "workspace"
OSV = "https://api.osv.dev/v1"
"""https://google.github.io/osv.dev/api/ It answers with the reports for one version of a
package of PyPI."""


class Level(StrEnum):
    """How bad a known hole is, in the words of GitHub's reviewed reports."""

    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    CRITICAL = "critical"
    NOT_RATED = "not_rated"
    """Nobody has rated it yet. It counts like a critical one."""

    @property
    def rank(self) -> int:
        return {"low": 1, "moderate": 2, "high": 3, "critical": 4, "not_rated": 4}[self.value]


class BlockFrom(StrEnum):
    """From which level a hole blocks a script."""

    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    CRITICAL = "critical"
    NEVER = "never"
    """Holes are shown, and block nothing."""

    def blocks(self, level: Level) -> bool:
        return self is not BlockFrom.NEVER and level.rank >= Level(self.value).rank


@dataclass(frozen=True, slots=True)
class Hole:
    package: str
    version: str
    id: str
    level: Level
    summary: str
    fixed_in: tuple[str, ...] = ()


class HolesNotChecked(Exception):
    """The database of holes could not be asked, so nobody knows."""


class HoleFinder(Protocol):
    def holes(self, packages: Sequence[tuple[str, str]]) -> list[Hole]:
        """The known holes of these versions. Raises `HolesNotChecked`."""
        ...


@dataclass(frozen=True, slots=True)
class Rule:
    """What the admin allows. Custom scripts are off until an admin turns them on."""

    allowed: bool = False
    max_gpus: int = 1
    block_from: BlockFrom = BlockFrom.HIGH
    """Proposed: high and critical holes block, lower ones are shown."""
    block_unchecked: bool = True
    """A package whose dependencies could not be checked does not run."""
    changed_by: str | None = None
    changed_at: datetime | None = None


class OsvHoles:
    """Asks OSV through the egress of the app, with names and versions of public packages
    only. The admin allows api.osv.dev for the purpose `list_update`."""

    def __init__(self, client: Callable[[], httpx.Client] | None = None) -> None:
        self._client = client or (
            lambda: registry.get(Security).egress.client(EgressPurpose.LIST_UPDATE, timeout=30)
        )

    def holes(self, packages: Sequence[tuple[str, str]]) -> list[Hole]:
        if not packages:
            return []
        try:
            with self._client() as http:
                queries = [
                    {"package": {"name": name, "ecosystem": "PyPI"}, "version": version}
                    for name, version in packages
                ]
                answer = self._json(http.post(f"{OSV}/querybatch", json={"queries": queries}))
                results = answer.get("results")
                if not isinstance(results, list) or len(results) != len(packages):
                    raise HolesNotChecked("The database of security holes gave an odd answer.")
                found = [
                    (name, version, str(report["id"]))
                    for (name, version), result in zip(packages, results, strict=True)
                    for report in (result or {}).get("vulns", ())
                ]
                ids = sorted({number for _, _, number in found})
                with ThreadPoolExecutor(4) as pool:
                    reports = dict(
                        zip(
                            ids,
                            pool.map(
                                lambda number: self._json(
                                    http.get(f"{OSV}/vulns/{quote(number, safe='')}")
                                ),
                                ids,
                            ),
                            strict=True,
                        )
                    )
        except httpx.HTTPError as error:
            raise HolesNotChecked(
                f"api.osv.dev cannot be reached ({type(error).__name__})."
            ) from None
        except Exception as error:
            if isinstance(error, HolesNotChecked) or problem_code(error) is None:
                raise
            raise HolesNotChecked(str(getattr(error, "detail", error))) from None
        return [
            _hole(name, version, reports[number])
            for name, version, number in found
            if not reports[number].get("withdrawn")
        ]

    @staticmethod
    def _json(answer: httpx.Response) -> dict[str, Any]:
        if answer.status_code != 200:
            raise HolesNotChecked(f"api.osv.dev answered with status {answer.status_code}.")
        try:
            data = answer.json()
        except ValueError:
            raise HolesNotChecked("api.osv.dev gave an answer that is not JSON.") from None
        if not isinstance(data, dict):
            raise HolesNotChecked("api.osv.dev gave an odd answer.")
        return data


def problem_code(error: Exception) -> str | None:
    code = getattr(error, "code", None)
    return code if isinstance(code, str) and "." in code else None


def _hole(package: str, version: str, report: dict[str, Any]) -> Hole:
    word = str((report.get("database_specific") or {}).get("severity") or "").lower()
    level = Level(word) if word in {"low", "moderate", "high", "critical"} else Level.NOT_RATED
    fixed = sorted(
        {
            str(event["fixed"])
            for affected in report.get("affected") or ()
            for ranges in affected.get("ranges") or ()
            for event in ranges.get("events") or ()
            if isinstance(event, dict) and "fixed" in event
        }
    )
    aliases = [str(alias) for alias in report.get("aliases") or () if str(alias).startswith("CVE")]
    return Hole(
        package=package,
        version=version,
        id=aliases[0] if aliases else str(report.get("id")),
        level=level,
        summary=str(report.get("summary") or report.get("details") or "")[:300],
        fixed_in=tuple(fixed),
    )


@dataclass(frozen=True, slots=True)
class Script:
    """One package, as the screens show it."""

    id: str
    project_id: str
    name: str
    digest: str
    entry: str
    gpus: int
    silence_minutes: int
    wheels: tuple[tuple[str, str], ...]
    holes: tuple[Hole, ...]
    checked_at: datetime | None
    check_problem: str | None
    added_by: str
    added_at: datetime
    problems: tuple[TrainingError, ...]
    """What keeps it from running now. Empty when it may run."""

    @property
    def ref(self) -> ScriptRef:
        return ScriptRef(name=self.name, digest=self.digest, gpus=self.gpus)


class Scripts:
    def __init__(self, folder: Callable[[], Path], holes: HoleFinder | None = None) -> None:
        self._folder = folder
        self.finder: HoleFinder = holes or OsvHoles()
        self._lock = threading.Lock()

    @property
    def _security(self) -> Security:
        return registry.get(Security)

    def root(self) -> Path:
        """The folder of all packages, in the folder of the runs of the workspace."""
        folder = self._folder() / "_scripts"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def place(self, digest: str) -> Path:
        return self.root() / digest.removeprefix("sha256:")

    # --- the rule ---------------------------------------------------------------------

    def rule(self) -> Rule:
        with db.session() as session:
            row = session.get(ScriptRuleRow, RULE_ID)
        if row is None:
            return Rule()
        return Rule(
            allowed=row.allowed,
            max_gpus=row.max_gpus,
            block_from=BlockFrom(row.block_from),
            block_unchecked=row.block_unchecked,
            changed_by=row.changed_by,
            changed_at=row.changed_at,
        )

    def set_rule(self, rule: Rule, *, actor: str) -> Rule:
        if not 1 <= rule.max_gpus <= 8:
            raise TrainingError(
                "A script may use from 1 to 8 GPUs.", code="training.script_rule_invalid"
            )
        with db.session() as session:
            row = session.get(ScriptRuleRow, RULE_ID)
            values = {
                "allowed": rule.allowed,
                "max_gpus": rule.max_gpus,
                "block_from": rule.block_from.value,
                "block_unchecked": rule.block_unchecked,
                "changed_by": actor,
                "changed_at": utc_now(),
            }
            if row is None:
                session.add(ScriptRuleRow(id=RULE_ID, **values))
            else:
                for name, value in values.items():
                    setattr(row, name, value)
            self._security.audit.record(
                "training.script_rule_changed",
                "script_rule",
                RULE_ID,
                {
                    "allowed": rule.allowed,
                    "max_gpus": rule.max_gpus,
                    "block_from": rule.block_from.value,
                    "block_unchecked": rule.block_unchecked,
                },
                category=AuditCategory.POLICY_CHANGE,
                result=AuditResult.SUCCEEDED,
                session=session,
            )
        return self.rule()

    # --- the packages -----------------------------------------------------------------

    def add(self, project_id: str, archive: Path, *, actor: str) -> Script:
        """Unpacks a package, checks its dependencies for known holes, and keeps it."""
        with tempfile.TemporaryDirectory(dir=self.root(), prefix=".new-") as temporary:
            unpacked = Path(temporary) / "package"
            manifest = unpack_package(archive, unpacked)
            digest = package_digest(unpacked)
            target = self.place(digest)
            with self._lock:
                if not target.is_dir():
                    unpacked.rename(target)
        with db.session() as session:
            known = session.scalar(
                sa.select(ScriptRow).where(
                    ScriptRow.project_id == project_id, ScriptRow.digest == digest
                )
            )
            if known is not None:
                raise TrainingError(
                    f"This package is in the project already, as “{known.name}”.",
                    code="training.script_exists",
                    status=409,
                    next_step="Use the one that is there, or change the package first.",
                )
            row = ScriptRow(
                id=new_id(),
                project_id=project_id,
                name=manifest.name,
                digest=digest,
                entry=manifest.entry,
                gpus=manifest.gpus,
                silence_minutes=manifest.silence_minutes,
                wheels=[
                    {"name": package_name(wheel.name), "version": wheel.version}
                    for wheel in manifest.wheels
                ],
                added_by=actor,
                added_at=utc_now(),
            )
            session.add(row)
            self._security.audit.record(
                "training.script_added",
                "script",
                row.id,
                {"name": manifest.name, "digest": digest, "wheels": len(manifest.wheels)},
                result=AuditResult.SUCCEEDED,
                project_id=project_id,
                session=session,
            )
            script_id = row.id
        return self.check_holes(script_id)

    def check_holes(self, script_id: str) -> Script:
        """Asks the database of holes again, for example when new holes became known."""
        row = self._row(script_id)
        packages = [(str(w["name"]), str(w["version"])) for w in row.wheels]
        problem: str | None = None
        try:
            found = self.finder.holes(packages)
        except HolesNotChecked as error:
            # What an earlier check found still holds.
            problem = str(error)[:300]
        with db.session() as session:
            saved = session.get(ScriptRow, script_id)
            assert saved is not None
            saved.check_problem = problem
            if problem is None:
                saved.holes = [_saved(hole) for hole in found]
                saved.checked_at = utc_now()
            self._security.audit.record(
                "training.script_checked",
                "script",
                script_id,
                {"holes": len(saved.holes)} if problem is None else {"reason": problem},
                result=AuditResult.SUCCEEDED if problem is None else AuditResult.FAILED,
                project_id=saved.project_id,
                session=session,
            )
        return self.get(script_id)

    def list(self, project_id: str) -> list[Script]:
        with db.session() as session:
            rows = session.scalars(
                sa.select(ScriptRow)
                .where(ScriptRow.project_id == project_id)
                .order_by(ScriptRow.added_at.desc(), ScriptRow.id.desc())
            ).all()
        rule = self.rule()
        return [self._script(row, rule) for row in rows]

    def get(self, script_id: str) -> Script:
        return self._script(self._row(script_id), self.rule())

    def remove(self, script_id: str) -> None:
        """Runs keep their own copy, so they are not touched."""
        row = self._row(script_id)
        with db.session() as session:
            session.execute(sa.delete(ScriptRow).where(ScriptRow.id == script_id))
            others = session.scalar(
                sa.select(sa.func.count())
                .select_from(ScriptRow)
                .where(ScriptRow.digest == row.digest)
            )
            self._security.audit.record(
                "training.script_removed",
                "script",
                script_id,
                {"name": row.name, "digest": row.digest},
                result=AuditResult.SUCCEEDED,
                project_id=row.project_id,
                session=session,
            )
        if not others:
            shutil.rmtree(self.place(row.digest), ignore_errors=True)

    def find(self, project_id: str, digest: str) -> Script:
        with db.session() as session:
            row = session.scalar(
                sa.select(ScriptRow).where(
                    ScriptRow.project_id == project_id, ScriptRow.digest == digest
                )
            )
        if row is None:
            raise TrainingError(
                "The script that the run file names is not in this project.",
                code="training.script_not_found",
                status=404,
                next_step="Add the package under Training, Custom scripts, then start again.",
            )
        return self._script(row, self.rule())

    # --- runs -------------------------------------------------------------------------

    def require_runnable(self, spec: RunSpec, project_id: str) -> Script:
        """Everything that the engine can check before a run of a script. The worker checks the
        rest, such as the box and the GPUs that it really got."""
        assert spec.script is not None
        script = self.find(project_id, spec.script.digest)
        problems = list(script.problems)
        rule = self.rule()
        if spec.script.gpus > rule.max_gpus:
            problems.append(_too_many_gpus(spec.script.gpus, rule.max_gpus))
        target = spec.target.kind
        if target is TargetKind.LOCAL_APPLE or (
            target not in ON_A_SERVER and not sys.platform.startswith("linux")
        ):
            problems.append(
                TrainingError(
                    "Custom scripts run only on Linux, because this version of the app can lock "
                    "them in only there.",
                    code="training.script_needs_linux",
                    next_step="Run it on a Linux computer or on a Linux GPU server.",
                )
            )
        if problems:
            raise problems[0]
        return script

    def bring(self, spec: RunSpec, folder: RunFolder) -> None:
        """Copies the package into the run folder, where the worker reads it."""
        assert spec.script is not None
        source = self.place(spec.script.digest)
        target = folder.path / SCRIPT_FOLDER
        if target.is_dir() and package_digest(target) == spec.script.digest:
            return
        shutil.rmtree(target, ignore_errors=True)
        folder.path.mkdir(parents=True, exist_ok=True)
        if not source.is_dir():
            raise TrainingError(
                "The files of the script are not on this computer any more.",
                code="training.script_files_missing",
                next_step="Add the package again, then start the run again.",
            )
        shutil.copytree(source, target, symlinks=True)
        check_package(target)

    # --- inside -----------------------------------------------------------------------

    def _row(self, script_id: str) -> ScriptRow:
        with db.session() as session:
            row = session.get(ScriptRow, script_id)
        if row is None:
            raise TrainingError(
                "This script is not there any more.",
                code="training.script_not_found",
                status=404,
                next_step="Open the list of scripts again.",
            )
        return row

    def _script(self, row: ScriptRow, rule: Rule) -> Script:
        holes = tuple(_hole_of(saved) for saved in row.holes)
        return Script(
            id=row.id,
            project_id=row.project_id,
            name=row.name,
            digest=row.digest,
            entry=row.entry,
            gpus=row.gpus,
            silence_minutes=row.silence_minutes,
            wheels=tuple((str(w["name"]), str(w["version"])) for w in row.wheels),
            holes=holes,
            checked_at=row.checked_at,
            check_problem=row.check_problem,
            added_by=row.added_by,
            added_at=row.added_at,
            problems=tuple(_problems(row, holes, rule)),
        )


def _problems(row: ScriptRow, holes: Iterable[Hole], rule: Rule) -> Iterable[TrainingError]:
    if not rule.allowed:
        yield TrainingError(
            "Custom scripts are turned off in this workspace.",
            code="training.scripts_not_allowed",
            next_step="Ask an admin to allow custom scripts under Training, Custom scripts.",
        )
    if row.gpus > rule.max_gpus:
        yield _too_many_gpus(row.gpus, rule.max_gpus)
    blocking = [hole for hole in holes if rule.block_from.blocks(hole.level)]
    if blocking:
        first = blocking[0]
        more = f", and {len(blocking) - 1} more" if len(blocking) > 1 else ""
        fixed = f" It is fixed in {', '.join(first.fixed_in[:3])}." if first.fixed_in else ""
        yield TrainingError(
            f"{first.package} {first.version} has a known security hole ({first.id}, "
            f"{first.level.value.replace('_', ' ')}){more}.{fixed}",
            code="training.script_has_holes",
            next_step="Put a fixed version of the dependency into the package, and add it again.",
        )
    if row.wheels and row.checked_at is None and rule.block_unchecked:
        yield TrainingError(
            "The dependencies of this script could not be checked for known security holes"
            + (f": {row.check_problem}" if row.check_problem else "."),
            code="training.script_not_checked",
            next_step="Check again when the app can reach api.osv.dev, or ask an admin.",
        )


def _too_many_gpus(wanted: int, most: int) -> TrainingError:
    return TrainingError(
        f"The script asks for {wanted} GPUs, and the admin allows {most} for a script.",
        code="training.script_too_many_gpus",
        next_step="Lower gpus in nx_script.toml, or ask an admin to allow more.",
    )


def _saved(hole: Hole) -> dict[str, Any]:
    values = asdict(hole)
    values["level"] = hole.level.value
    values["fixed_in"] = list(hole.fixed_in)
    return values


def _hole_of(saved: dict[str, Any]) -> Hole:
    return Hole(
        package=str(saved["package"]),
        version=str(saved["version"]),
        id=str(saved["id"]),
        level=Level(saved["level"]),
        summary=str(saved.get("summary", "")),
        fixed_in=tuple(saved.get("fixed_in") or ()),
    )

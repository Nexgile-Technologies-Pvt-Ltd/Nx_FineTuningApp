"""The category list of a project, and the rules by folder."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import sqlalchemy as sa
from sqlalchemy.orm import Session

from nx_engine.contracts.security import DetailValue, Security
from nx_engine.contracts.sources import DocumentFilter, Sources, iter_documents
from nx_engine.core import db, registry
from nx_engine.core.errors import ConflictError, InvalidError, NotFoundError
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from .models import AssignmentRow, CategoryRow, FolderRuleRow, LabelRow

MAX_CATEGORIES = 60
MAX_NAME = 80
MAX_DESCRIPTION = 500


@dataclass(frozen=True, slots=True)
class NewCategory:
    name: str
    description: str = ""


class CategoryNotFoundError(NotFoundError):
    code = "curation.category_not_found"

    def __init__(self) -> None:
        super().__init__(
            "This category does not exist any more.", next_step="Load the list of categories again."
        )


class CategoryNotValidError(InvalidError):
    code = "curation.category_not_valid"


class Categories:
    """Adds, renames, merges, splits and removes categories. Assignments follow."""

    # ---- Read --------------------------------------------------------------------------

    def active(self, project_id: str) -> list[CategoryRow]:
        """The categories in use, by name."""
        with db.read_session() as session:
            return _active(session, project_id)

    def names(self, project_id: str) -> dict[str, str]:
        """The name of every category that ever was."""
        with db.read_session() as session:
            rows = session.execute(
                sa.select(CategoryRow.id, CategoryRow.name).where(
                    CategoryRow.project_id == project_id
                )
            )
            return {category_id: name for category_id, name in rows}

    # ---- Change ------------------------------------------------------------------------

    def add(self, project_id: str, new: Sequence[NewCategory]) -> list[CategoryRow]:
        """Add categories. Names that are there already are left as they are."""
        with db.session() as session:
            known = {row.name.casefold() for row in _active(session, project_id)}
            rows = []
            for item in new:
                name = _name(item.name)
                if name.casefold() in known:
                    continue
                known.add(name.casefold())
                rows.append(_row(project_id, name, _description(item.description)))
            if len(known) > MAX_CATEGORIES:
                raise CategoryNotValidError(
                    f"A project can have {MAX_CATEGORIES} categories, and this would make "
                    f"{len(known)}.",
                    next_step="Leave some out, or merge categories that are close to each other.",
                )
            session.add_all(rows)
            if rows:
                _log(session, "curation.categories_added", project_id, project_id, count=len(rows))
        return rows

    def change(self, category_id: str, name: str, description: str) -> CategoryRow:
        """Rename a category. Its documents stay in it."""
        with db.session() as session:
            row = _get(session, category_id)
            name = _name(name)
            for other in _active(session, row.project_id):
                if other.id != row.id and other.name.casefold() == name.casefold():
                    raise ConflictError(
                        f"There is already a category “{other.name}”.",
                        next_step="Choose another name, or merge the two.",
                        code="curation.category_conflict",
                    )
            row.name, row.description = name, _description(description)
            _log(session, "curation.category_changed", row.project_id, row.id)
        return row

    def merge(self, category_ids: Sequence[str], into: str) -> CategoryRow:
        """Move everything from some categories into another one, and end them."""
        with db.session() as session:
            target = _get(session, into)
            ending = [_get(session, category_id) for category_id in set(category_ids) - {into}]
            if not ending or any(row.project_id != target.project_id for row in ending):
                raise CategoryNotValidError(
                    "Merging needs two different categories of one project.",
                    next_step="Choose at least one other category.",
                )
            ids = [row.id for row in ending]
            for column in (
                AssignmentRow.category_id,
                AssignmentRow.first_category_id,
                AssignmentRow.second_category_id,
                FolderRuleRow.category_id,
                LabelRow.category_id,
            ):
                session.execute(
                    sa.update(column.class_).where(column.in_(ids)).values({column.key: into})
                )
            # First and second choice may be the same category now.
            session.execute(
                sa.update(AssignmentRow)
                .where(AssignmentRow.first_category_id == AssignmentRow.second_category_id)
                .values(second_category_id=None, second_confidence=None)
            )
            for row in ending:
                row.ended_at, row.merged_into = utc_now(), into
            _log(session, "curation.categories_merged", target.project_id, into, count=len(ids))
        return target

    def split(self, category_id: str, into: Sequence[NewCategory]) -> list[CategoryRow]:
        """Replace a category by several. Its documents wait until somebody, or the next
        run, has sorted them again, also those that a person had put there."""
        if len({_name(item.name).casefold() for item in into}) < 2:
            raise CategoryNotValidError(
                "A split needs at least two new categories with different names.",
                next_step="Add another name.",
            )
        with db.session() as session:
            row = _get(session, category_id)
            taken = {
                other.name.casefold()
                for other in _active(session, row.project_id)
                if other.id != row.id
            }
            for item in into:
                if _name(item.name).casefold() in taken:
                    raise ConflictError(
                        f"There is already a category “{_name(item.name)}”.",
                        next_step="Choose another name.",
                        code="curation.category_conflict",
                    )
            new = [_row(row.project_id, _name(c.name), _description(c.description)) for c in into]
            session.add_all(new)
            _end(session, row, "category_split")
            _log(session, "curation.category_split", row.project_id, row.id, count=len(new))
        return new

    def remove(self, category_id: str) -> None:
        """End a category. Its documents wait until somebody has sorted them again."""
        with db.session() as session:
            row = _get(session, category_id)
            _end(session, row, "category_removed")
            _log(session, "curation.category_removed", row.project_id, row.id)

    # ---- Folder rules ------------------------------------------------------------------

    def folder_rules(self, project_id: str) -> list[FolderRuleRow]:
        with db.read_session() as session:
            return list(
                session.scalars(
                    sa.select(FolderRuleRow)
                    .where(FolderRuleRow.project_id == project_id)
                    .order_by(FolderRuleRow.folder)
                )
            )

    def set_folder_rules(self, project_id: str, rules: Sequence[tuple[str, str]]) -> None:
        """Replace all folder rules. The deepest folder that fits a document decides."""
        cleaned: dict[str, str] = {}
        seen = set()
        for folder, category_id in rules:
            folder = clean_folder(folder)
            if folder.casefold() in seen:
                raise CategoryNotValidError(
                    f"The folder “{folder or 'everything'}” stands in two rules.",
                    next_step="Keep one of them.",
                )
            seen.add(folder.casefold())
            cleaned[folder] = category_id
        with db.session() as session:
            known = {row.id for row in _active(session, project_id)}
            if not set(cleaned.values()) <= known:
                raise CategoryNotFoundError
            session.execute(sa.delete(FolderRuleRow).where(FolderRuleRow.project_id == project_id))
            now = utc_now()
            session.add_all(
                FolderRuleRow(
                    id=new_id(),
                    project_id=project_id,
                    folder=folder,
                    category_id=category_id,
                    created_at=now,
                )
                for folder, category_id in cleaned.items()
            )
            _log(
                session,
                "curation.folder_rules_changed",
                project_id,
                project_id,
                count=len(cleaned),
            )

    def suggest_from_folders(self, project_id: str) -> list[NewCategory]:
        """The top folders as categories. This needs no model."""
        folders: Counter[str] = Counter()
        wanted = DocumentFilter(project_id=project_id)
        for document in iter_documents(registry.get(Sources), wanted):
            top = clean_folder(document.folder).split("/")[0]
            if top:
                folders[top] += 1
        return [
            NewCategory(re.sub(r"[_-]+", " ", name).strip()[:MAX_NAME] or name)
            for name, _ in folders.most_common(MAX_CATEGORIES)
        ]


def folder_category(folder: str, rules: Mapping[str, str]) -> str | None:
    """The category of the deepest rule that fits. `rules` maps small-letter folders to
    categories. An empty folder stands for everything."""
    parts = clean_folder(folder).casefold().split("/")
    for count in range(len(parts), -1, -1):
        found = rules.get("/".join(parts[:count]))
        if found is not None:
            return found
    return None


def clean_folder(folder: str) -> str:
    return "/".join(part.strip() for part in re.split(r"[/\\]+", folder) if part.strip())


def read_list(text: str) -> list[NewCategory]:
    """Read a pasted or imported list: one category in each line.

    `Name`, or `Name: what belongs here`. A tab or a semicolon works in place of the
    colon, so that two columns from a spreadsheet can be pasted. Bullets are dropped.
    """
    found = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", line).strip()
        if not line:
            continue
        name, description = [*re.split(r"\t|;|:\s", line, maxsplit=1), ""][:2]
        found.append(NewCategory(name.strip().strip('"'), description.strip().strip('"')))
    return found


def _name(name: str) -> str:
    name = " ".join(name.split())
    if not name or len(name) > MAX_NAME:
        raise CategoryNotValidError(
            f"The name of a category needs from 1 to {MAX_NAME} characters.",
            next_step="Give it a short name, and put the rest into the description.",
        )
    return name


def _description(description: str) -> str:
    description = " ".join(description.split())
    if len(description) > MAX_DESCRIPTION:
        raise CategoryNotValidError(
            f"A description can have {MAX_DESCRIPTION} characters, and this one has "
            f"{len(description):,}.",
            next_step="Say in one or two sentences what belongs here.",
        )
    return description


def _row(project_id: str, name: str, description: str) -> CategoryRow:
    return CategoryRow(
        id=new_id(),
        project_id=project_id,
        name=name,
        description=description,
        created_at=utc_now(),
        ended_at=None,
        merged_into=None,
    )


def _active(session: Session, project_id: str) -> list[CategoryRow]:
    rows = session.scalars(
        sa.select(CategoryRow).where(
            CategoryRow.project_id == project_id, CategoryRow.ended_at.is_(None)
        )
    )
    return sorted(rows, key=lambda row: (row.name.casefold(), row.id))


def _get(session: Session, category_id: str) -> CategoryRow:
    row = session.get(CategoryRow, category_id)
    if row is None or row.ended_at is not None:
        raise CategoryNotFoundError
    return row


def _end(session: Session, row: CategoryRow, why: str) -> None:
    session.execute(
        sa.update(AssignmentRow)
        .where(AssignmentRow.category_id == row.id)
        .values(
            category_id=None,
            decided_by=None,
            status="review",
            review_reason=why,
            asked_with=None,
            updated_at=utc_now(),
        )
    )
    session.execute(
        sa.update(AssignmentRow)
        .where(AssignmentRow.first_category_id == row.id)
        .values(first_category_id=None, confidence=None, asked_with=None)
    )
    session.execute(
        sa.update(AssignmentRow)
        .where(AssignmentRow.second_category_id == row.id)
        .values(second_category_id=None, second_confidence=None)
    )
    session.execute(sa.delete(FolderRuleRow).where(FolderRuleRow.category_id == row.id))
    session.execute(
        sa.update(LabelRow)
        .where(LabelRow.category_id == row.id)
        .values(category_id=None, labelled_at=None)
    )
    row.ended_at = utc_now()


def _log(
    session: Session, action: str, project_id: str, object_id: str, **details: DetailValue
) -> None:
    registry.get(Security).audit.record(
        action, "category", object_id, details, project_id=project_id, session=session
    )

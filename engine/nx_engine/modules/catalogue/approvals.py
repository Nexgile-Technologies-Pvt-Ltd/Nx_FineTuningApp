"""Legal approvals that unlock a restricted model for training on its output (CAT-4).

The app cannot read a contract. It keeps the document, says that it did not judge it, and
records who confirmed what the document says.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from io import BytesIO
from typing import BinaryIO, Protocol

from nx_engine.contracts.catalogue import (
    CatalogueError,
    LicenceClass,
    ModelEntry,
)
from nx_engine.contracts.projects import Projects
from nx_engine.contracts.security import Audit, AuditCategory
from nx_engine.core.ids import new_id
from nx_engine.modules.catalogue import store
from nx_engine.modules.catalogue.gate import terms_of
from nx_engine.modules.catalogue.records import Approval, Scope, ScopeKind

MAX_DOCUMENT_BYTES = 20_000_000


class DocumentStore(Protocol):
    """The part of ``core.artifacts`` that keeps the documents. On a team server each project has
    a folder and a key of its own. `project_id` is None for what is there for everybody."""

    def put(self, stream: BinaryIO, kind: str, project_id: str | None) -> str:
        """Stores a file and returns its SHA-256."""
        ...

    def keep(
        self, digest: str, approval_id: str, label: str, file_name: str, project_id: str | None
    ) -> None:
        """Say that an approval needs this file, so that no clean-up removes it."""
        ...


class ApprovalError(CatalogueError):
    code = "catalogue.approval_not_valid"
    status = 422
    next_step = "Correct the approval, then save it again."


class ApprovalNotFoundError(CatalogueError):
    code = "catalogue.approval_not_found"
    status = 404
    next_step = "Go back to the list of approvals and choose one that is there."


class ConfirmationNeededError(ApprovalError):
    """The person has to confirm a sentence first. `statement` is that sentence."""

    code = "catalogue.approval_confirmation_needed"
    next_step = "Read the document, then confirm the sentence with your name."

    def __init__(self, statement: str) -> None:
        self.statement = statement
        super().__init__(f"The app cannot judge the document. Please confirm: {statement}")


@dataclass(frozen=True, slots=True, kw_only=True)
class NewApproval:
    model_id: str
    scope: Scope
    document_name: str
    document: bytes
    approved_by: str
    confirmed_by: str
    starts_on: date
    ends_on: date
    confirmed_statement: str = ""
    """The sentence of `ConfirmationNeededError`, sent back by the screen."""


class Approvals:
    def __init__(
        self,
        *,
        tables: store.CatalogueStore,
        audit: Audit,
        projects: Projects,
        documents: DocumentStore,
        get_model: Callable[[str], ModelEntry],
        clock: Callable[[], datetime],
    ) -> None:
        self._tables = tables
        self._audit = audit
        self._projects = projects
        self._documents = documents
        self._get_model = get_model
        self._clock = clock

    def list(self, model_id: str | None = None) -> list[Approval]:
        """The newest first, with those that have ended."""
        found = [a for a in self._tables.approvals() if model_id in (None, a.model_id)]
        return sorted(found, key=lambda approval: approval.id, reverse=True)

    def attach(self, new: NewApproval) -> Approval:
        entry = self.check(new)
        terms = terms_of(entry)
        statement = confirmation_statement(entry, new)
        if new.confirmed_statement != statement:
            raise ConfirmationNeededError(statement)
        project_id = self._project_of(new.scope)
        digest = self._documents.put(BytesIO(new.document), "approval", project_id)
        approval = Approval(
            id=new_id(),
            model_id=entry.id,
            scope=new.scope,
            document_name=new.document_name.strip(),
            document_digest=digest,
            document_bytes=len(new.document),
            approved_by=new.approved_by.strip(),
            confirmed_by=new.confirmed_by.strip(),
            starts_on=new.starts_on,
            ends_on=new.ends_on,
            terms_name=terms[0].name,
            terms_version=terms[0].version,
            created_at=self._clock(),
        )
        with self._tables.begin() as session:
            self._log("catalogue.approval_attached", approval, session)
            store.add_approval(session, approval)
            self._documents.keep(
                digest,
                approval.id,
                f"Approval for {entry.name}",
                approval.document_name,
                project_id,
            )
        return approval

    def _project_of(self, scope: Scope) -> str | None:
        """None when the approval is for more than one project."""
        if scope.kind is ScopeKind.LINE:
            return self._projects.get_line(scope.id or "").project_id
        return scope.id if scope.kind is ScopeKind.PROJECT else None

    def revoke(self, approval_id: str, reason: str) -> Approval:
        approval = next((a for a in self._tables.approvals() if a.id == approval_id), None)
        if approval is None:
            raise ApprovalNotFoundError("This approval is not there.")
        reason = reason.strip()
        if not reason or len(reason) > 300:
            raise ApprovalError("Say in one line of at most 300 characters why it ends.")
        if approval.revoked_at is not None:
            return approval
        now = self._clock()
        with self._tables.begin() as session:
            self._log("catalogue.approval_revoked", approval, session, reason=reason)
            store.revoke_approval(session, approval_id, now, reason)
        return replace(approval, revoked_at=now, revoked_reason=reason)

    def check(self, new: NewApproval) -> ModelEntry:
        """Refuse what cannot be an approval. Returns the model that it is for."""
        entry = self._get_model(new.model_id)
        terms = terms_of(entry)
        if not terms or terms[0].licence_class is not LicenceClass.RESTRICTED:
            raise ApprovalError(
                f"{entry.name} is not locked by its terms, so an approval would change nothing.",
                next_step="Go back. Its page says why a model is allowed or refused.",
            )
        for value, what in (
            (new.approved_by, "who approved it"),
            (new.confirmed_by, "who attached it"),
            (new.document_name, "the name of the document"),
        ):
            if not value.strip() or len(value) > 200:
                raise ApprovalError(f"The approval does not say {what}, in at most 200 characters.")
        if len(new.document) > MAX_DOCUMENT_BYTES:
            raise ApprovalError("The document is larger than 20 MB.")
        if new.ends_on < new.starts_on:
            raise ApprovalError("The approval ends before it starts.")
        if new.ends_on < self._clock().date():
            raise ApprovalError("The approval has already ended.")
        if new.scope.kind is ScopeKind.PROJECT:
            self._projects.get(new.scope.id or "")
        if new.scope.kind is ScopeKind.LINE:
            self._projects.get_line(new.scope.id or "")
        return entry

    def _log(
        self, action: str, approval: Approval, session: object, reason: str | None = None
    ) -> None:
        self._audit.record(
            action,
            "catalogue_approval",
            approval.id,
            {
                "model_id": approval.model_id,
                "scope": approval.scope.kind.value,
                "scope_id": approval.scope.id,
                "document_name": approval.document_name,
                "document_sha256": approval.document_digest,
                "document_bytes": approval.document_bytes,
                "approved_by": approval.approved_by,
                "confirmed_by": approval.confirmed_by,
                "starts_on": approval.starts_on.isoformat(),
                "ends_on": approval.ends_on.isoformat(),
                "terms": approval.terms_name,
                "terms_version": approval.terms_version,
                "content_judged_by_app": False,
                "reason": reason,
            },
            category=AuditCategory.APPROVAL,
            session=session,
        )


def confirmation_statement(entry: ModelEntry, new: NewApproval) -> str:
    """What the person confirms. It names the odd file, because the app cannot read it."""
    until = new.ends_on.isoformat()
    if not new.document:
        return (
            f"The file “{new.document_name}” is empty. I confirm that {new.approved_by.strip()} "
            f"approved training on the output of {entry.name} until {until}, and I can show it."
        )
    return (
        f"I have read “{new.document_name}”. It says that {new.approved_by.strip()} approved "
        f"training on the output of {entry.name} until {until}."
    )

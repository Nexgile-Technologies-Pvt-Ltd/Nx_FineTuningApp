"""Tables of `security`. No other module may import this file."""

from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import datetime
from typing import Protocol

from sqlalchemy import ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from nx_engine.core import db


class Sessions(Protocol):
    """Where the services read and write. `core.db` itself fits, and so does one `Database`."""

    def session(self) -> AbstractContextManager[Session]:
        """Read and write. Commits at the end of the block, rolls back when it raises."""
        ...

    def read_session(self) -> AbstractContextManager[Session]: ...


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `security_`."""

    metadata = db.metadata_for("security")
    type_annotation_map = db.TYPES


class AuditRow(Base):
    """One entry of the activity log. Triggers refuse to change or delete it."""

    __tablename__ = "security_audit_entries"
    __table_args__ = (
        Index(None, "action"),
        Index(None, "category"),
        Index(None, "object_type", "object_id"),
        Index(None, "project_id"),
    )

    number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    id: Mapped[str] = mapped_column(unique=True)
    at: Mapped[datetime]
    actor_kind: Mapped[str]
    actor_name: Mapped[str]
    actor_id: Mapped[str | None]
    """Empty in the desktop app, and for what the app does by itself."""
    action: Mapped[str]
    category: Mapped[str]
    object_type: Mapped[str]
    object_id: Mapped[str]
    project_id: Mapped[str | None]
    result: Mapped[str]
    details: Mapped[str]
    """JSON, exactly as it went into the digest."""
    previous_digest: Mapped[str]
    digest: Mapped[str]


class AuditHeadRow(Base):
    """The number and the digest of the last entry. Without it, nobody would see that the
    newest entries are missing. The first migration adds the only row."""

    __tablename__ = "security_audit_head"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    number: Mapped[int]
    digest: Mapped[str]


class SecretRow(Base):
    """The list of secrets. The values are in the store of the operating system."""

    __tablename__ = "security_secrets"

    name: Mapped[str] = mapped_column(primary_key=True)
    label: Mapped[str]
    screen_path: Mapped[str | None]
    version: Mapped[str | None]
    parts: Mapped[int]
    updated_at: Mapped[datetime]


class EgressRuleRow(Base):
    """An address that the user allowed for one purpose."""

    __tablename__ = "security_egress_rules"
    __table_args__ = (UniqueConstraint("purpose", "host", "port"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    purpose: Mapped[str]
    host: Mapped[str]
    port: Mapped[int]
    internal: Mapped[bool]
    note: Mapped[str]
    managed: Mapped[bool]
    added_at: Mapped[datetime]


class ConnectionRow(Base):
    """One outgoing connection, or one that was refused. No path, query or content."""

    __tablename__ = "security_connections"
    __table_args__ = (Index(None, "state"), Index(None, "host", "purpose"))

    id: Mapped[str] = mapped_column(primary_key=True)
    """Ordered by time."""
    purpose: Mapped[str]
    host: Mapped[str]
    port: Mapped[int]
    state: Mapped[str]
    refusal: Mapped[str | None]
    via_proxy: Mapped[bool]
    bytes_sent: Mapped[int]
    bytes_received: Mapped[int]
    started_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]


class SettingRow(Base):
    """A choice of the user, such as offline mode or the company's proxy."""

    __tablename__ = "security_settings"

    name: Mapped[str] = mapped_column(primary_key=True)
    value: Mapped[str]


class IdentityProviderRow(Base):
    """A login service of the company (R2, team server only)."""

    __tablename__ = "security_identity_providers"

    id: Mapped[str] = mapped_column(primary_key=True)
    kind: Mapped[str]
    name: Mapped[str]
    settings: Mapped[str]
    """JSON. The client secret of OIDC is not in here: it is a secret like the others."""
    added_at: Mapped[datetime]


class PersonRow(Base):
    """Somebody who signed in at least once. The provider and its own ID say who it is. The
    mail address is for people to read, because two providers can use the same one."""

    __tablename__ = "security_people"
    __table_args__ = (UniqueConstraint("provider_id", "subject"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    provider_id: Mapped[str]
    subject: Mapped[str]
    name: Mapped[str]
    email: Mapped[str | None]
    added_at: Mapped[datetime]
    signed_in_at: Mapped[datetime]
    groups: Mapped[str | None]
    """JSON list, from the last sign-in. For the page that says why somebody may do something."""


class RoleRuleRow(Base):
    """Whoever is in this group of the provider has this role."""

    __tablename__ = "security_role_rules"
    __table_args__ = (UniqueConstraint("provider_id", "group_name", "role", "project_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    provider_id: Mapped[str]
    group_name: Mapped[str]
    role: Mapped[str]
    project_id: Mapped[str]
    """Empty means every project."""
    added_at: Mapped[datetime]


class SignInRow(Base):
    """A sign-in that has begun. It is gone after some minutes, or when the app has its
    session. All codes are here as digests, so a copy of the database opens nothing."""

    __tablename__ = "security_sign_ins"

    state_digest: Mapped[str] = mapped_column(primary_key=True)
    provider_id: Mapped[str]
    browser_digest: Mapped[str]
    asked: Mapped[str]
    """JSON: what the answer of the provider has to match."""
    challenge: Mapped[str]
    app_state: Mapped[str]
    port: Mapped[int | None]
    ends_at: Mapped[datetime]
    answered: Mapped[bool]
    code_digest: Mapped[str | None] = mapped_column(unique=True)
    person_id: Mapped[str | None]
    groups: Mapped[str | None]
    how: Mapped[str | None]
    """How the person proved who they are, in the words of the provider."""
    session_until: Mapped[datetime | None]
    """The provider can ask for a shorter session."""


class SessionRow(Base):
    """An open session. When it ends, the row is deleted. The log keeps what happened."""

    __tablename__ = "security_sessions"
    __table_args__ = (Index(None, "person_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    token_digest: Mapped[str] = mapped_column(unique=True)
    person_id: Mapped[str]
    groups: Mapped[str]
    """JSON: the groups that the provider named at the sign-in."""
    device: Mapped[str]
    started_at: Mapped[datetime]
    used_at: Mapped[datetime]
    ends_at: Mapped[datetime]


class SyncRow(Base):
    """A login service that sends its people and groups by itself (SCIM)."""

    __tablename__ = "security_syncs"

    provider_id: Mapped[str] = mapped_column(primary_key=True)
    token_digest: Mapped[str] = mapped_column(unique=True)
    token_made_at: Mapped[datetime]
    decides: Mapped[bool]
    """True: only people from this list may sign in, and their roles come from these groups.
    False: the list fills up, and the groups of each sign-in still count."""
    heard_at: Mapped[datetime | None]


class SyncedPersonRow(Base):
    """Somebody whom the login service sent. `PersonRow` is somebody who has signed in."""

    __tablename__ = "security_synced_people"
    __table_args__ = (
        UniqueConstraint("provider_id", "user_name_key"),
        Index(None, "provider_id", "external_id"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    provider_id: Mapped[str]
    user_name_key: Mapped[str]
    """In small letters, because the standard does not tell upper and lower case apart."""
    external_id: Mapped[str | None]
    email_key: Mapped[str | None]
    data: Mapped[str]
    """JSON: the few fields that the app keeps, as the login service spelled them."""
    active: Mapped[bool]
    paused: Mapped[bool]
    """They were switched off once. Until an admin says yes, they cannot sign in again."""
    version: Mapped[int]
    created_at: Mapped[datetime]
    changed_at: Mapped[datetime]


class SyncedGroupRow(Base):
    __tablename__ = "security_synced_groups"
    __table_args__ = (UniqueConstraint("provider_id", "name_key"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    provider_id: Mapped[str]
    name: Mapped[str]
    name_key: Mapped[str]
    external_id: Mapped[str | None]
    version: Mapped[int]
    created_at: Mapped[datetime]
    changed_at: Mapped[datetime]


class SyncedMemberRow(Base):
    __tablename__ = "security_synced_members"
    __table_args__ = (Index(None, "member_id"),)

    group_id: Mapped[str] = mapped_column(
        ForeignKey("security_synced_groups.id", ondelete="CASCADE"), primary_key=True
    )
    member_id: Mapped[str] = mapped_column(
        ForeignKey("security_synced_people.id", ondelete="CASCADE"), primary_key=True
    )


class CustomRoleRow(Base):
    """A role that an admin made from the rights of the app (ADM-8)."""

    __tablename__ = "security_custom_roles"

    id: Mapped[str] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(unique=True)
    rights: Mapped[str]
    """JSON list."""
    business_units: Mapped[str]
    data_classes: Mapped[str]
    regions: Mapped[str]
    """Three JSON lists. An empty one sets no limit."""
    made_by: Mapped[str]
    made_at: Mapped[datetime]


class ProjectLabelRow(Base):
    """What a custom role can ask of a project, next to its business unit."""

    __tablename__ = "security_project_labels"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    data_class: Mapped[str | None]
    region: Mapped[str | None]


class LogTargetRow(Base):
    """A SIEM that gets the activity log (ADM-9). The log itself is the waiting line: the row only
    remembers the last entry that arrived."""

    __tablename__ = "security_log_targets"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    kind: Mapped[str]
    settings: Mapped[str]
    """JSON: the address and how to send. A token is with the other secrets."""
    is_on: Mapped[bool]
    added_at: Mapped[datetime]
    last_number: Mapped[int]
    """The last entry that the SIEM has confirmed."""
    last_sent_at: Mapped[datetime | None]
    failing_since: Mapped[datetime | None]
    problem: Mapped[str | None]
    next_step: Mapped[str | None]
    limit_warned: Mapped[bool]


class AlertRow(Base):
    """A message that has to reach a person soon. It stays here until it was sent or given up."""

    __tablename__ = "security_alerts"
    __table_args__ = (Index(None, "state"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    about: Mapped[str]
    """The action in the activity log that it is about."""
    object_id: Mapped[str]
    says: Mapped[str]
    made_at: Mapped[datetime]
    state: Mapped[str]
    tries: Mapped[int]
    next_try_at: Mapped[datetime]
    problem: Mapped[str | None]


class EmergencyCodeRow(Base):
    """A code for emergency access (ADM-11). It works once."""

    __tablename__ = "security_emergency_codes"

    id: Mapped[str] = mapped_column(primary_key=True)
    code_digest: Mapped[str] = mapped_column(unique=True)
    place: Mapped[str]
    """Where it is kept, in the words of the admin who made it."""
    made_by: Mapped[str]
    made_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class EmergencyUseRow(Base):
    """One time that somebody used emergency access."""

    __tablename__ = "security_emergency_uses"
    __table_args__ = (Index(None, "session_id"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    place: Mapped[str]
    session_id: Mapped[str]
    person_id: Mapped[str | None]
    """None: they were not signed in, because the login service did not work, for example."""
    name: Mapped[str]
    """Without a sign-in, this is only what they typed."""
    why: Mapped[str]
    started_at: Mapped[datetime]
    ends_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]
    ended_because: Mapped[str | None]
    checked_by: Mapped[str | None]
    """Who has read the report."""
    checked_at: Mapped[datetime | None]

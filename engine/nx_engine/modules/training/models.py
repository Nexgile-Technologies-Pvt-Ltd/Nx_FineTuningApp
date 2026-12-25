"""Tables of `training`. No other module may import this file."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from nx_engine.core import db


class Base(DeclarativeBase):
    """The tables of this module. Every table name starts with `training_`."""

    metadata = db.metadata_for("training")
    type_annotation_map = db.TYPES | {
        dict[str, Any]: JSON(none_as_null=True),
        list[dict[str, Any]]: JSON(),
        list[str]: JSON(),
    }


class LaunchRow(Base):
    """Runs that were started together."""

    __tablename__ = "training_launches"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    created_at: Mapped[datetime]
    left_out: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    """Candidates that were not started, with the reason."""


class SearchRow(Base):
    """A search for good settings. Its trials are runs, one after the other."""

    __tablename__ = "training_searches"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    model_id: Mapped[str]
    model_name: Mapped[str]
    target_id: Mapped[str]
    run_file: Mapped[str]
    """With the recommended settings. Each trial is this file with a few other values."""
    ranges: Mapped[list[dict[str, Any]]]
    seed: Mapped[int]
    """Decides which settings come next."""
    most_trials: Mapped[int]
    limit_seconds: Mapped[int]
    """The working time of all trials together. The limits of time and money, whichever is
    lower."""
    limit_micros: Mapped[int | None]
    planned_seconds: Mapped[int | None]
    planned_micros: Mapped[int | None]
    """The upper estimate of one trial. Both together are the price of a second."""
    currency: Mapped[str | None]
    second_seed: Mapped[bool] = mapped_column(default=False)
    """The next trial has the best settings again, with another seed."""
    state: Mapped[str] = mapped_column(index=True)
    code: Mapped[str | None]
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    created_at: Mapped[datetime]
    ended_at: Mapped[datetime | None]


class RunRow(Base):
    """One run. Its events, checkpoints and result are files in `runs/<id>/`."""

    __tablename__ = "training_runs"

    id: Mapped[str] = mapped_column(primary_key=True)
    launch_id: Mapped[str | None] = mapped_column(
        ForeignKey("training_launches.id", ondelete="CASCADE"), index=True
    )
    search_id: Mapped[str | None] = mapped_column(
        ForeignKey("training_searches.id", ondelete="CASCADE"), index=True
    )
    """Set for a trial. Lists of runs leave trials out."""
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    model_id: Mapped[str]
    model_name: Mapped[str]
    run_file: Mapped[str]
    """The file itself, so that a run can be read when its folder is gone."""
    digest: Mapped[str] = mapped_column(index=True)
    state: Mapped[str] = mapped_column(index=True)
    code: Mapped[str | None]
    """A stable name for the reason, such as `out_of_memory`."""
    reason: Mapped[str | None]
    next_step: Mapped[str | None]
    target_id: Mapped[str]
    parent_run_id: Mapped[str | None]
    parent_step: Mapped[int | None]
    changes: Mapped[dict[str, Any]] = mapped_column(default=dict)
    """For a fork: field name to its old and its new value."""
    repeats_run_id: Mapped[str | None]
    base_weights_digest: Mapped[str | None]
    start_with: Mapped[dict[str, Any] | None]
    """What the start needs beside the run file. None once `compute` has the run. A run that
    still has it when the engine starts is started again."""
    planned_seconds: Mapped[int | None]
    planned_micros: Mapped[int | None]
    """The upper estimate for the whole run. `money.py` uses these."""
    currency: Mapped[str | None]
    reservation_id: Mapped[str | None]
    held_micros: Mapped[int | None]
    """What is held now, for the time since the last payment."""
    part_started_at: Mapped[datetime | None]
    more_reservations: Mapped[list[str]] = mapped_column(default=list)
    settled_seconds: Mapped[int] = mapped_column(default=0)
    """GPU time that is paid. A run pays at each pause, and at its end."""
    estimate: Mapped[dict[str, Any] | None]
    """Memory, time and cost as they were estimated at the start (`plan.RunEstimate`)."""
    estimate_id: Mapped[str | None]
    verdict_id: Mapped[str | None]
    """Of the fit check that allowed the start (`StartDecision`), for VIS-8."""
    result_files: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    sample: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime]
    started_at: Mapped[datetime | None]
    ended_at: Mapped[datetime | None]


class TrialRow(Base):
    """What a search knows about one of its runs. It stays when the files of the run go."""

    __tablename__ = "training_trials"

    run_id: Mapped[str] = mapped_column(
        ForeignKey("training_runs.id", ondelete="CASCADE"), primary_key=True
    )
    search_id: Mapped[str] = mapped_column(
        ForeignKey("training_searches.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int]
    """Counted from 1."""
    values: Mapped[dict[str, Any]]
    """Field of the run file to its value, for the settings that are searched."""
    seed: Mapped[int]
    ended: Mapped[bool] = mapped_column(default=False)
    weak: Mapped[bool] = mapped_column(default=False)
    """The search ended it, because it was behind the others."""
    loss: Mapped[float | None]
    """The lowest validation loss of its last part."""
    best_step: Mapped[int | None]
    steps: Mapped[int] = mapped_column(default=0)
    """Of its last part, as `total_steps`."""
    total_steps: Mapped[int | None]
    used_seconds: Mapped[int] = mapped_column(default=0)
    has_files: Mapped[bool] = mapped_column(default=True)
    """False when its checkpoints were deleted, because others were better."""


class ScriptRow(Base):
    """A custom training script of a project (TRN-16). Its files are in the folder of the
    scripts, by digest."""

    __tablename__ = "training_scripts"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    digest: Mapped[str]
    entry: Mapped[str]
    gpus: Mapped[int]
    silence_minutes: Mapped[int]
    wheels: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    """Name and version of each dependency."""
    holes: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    """Known security holes of the dependencies, when they were checked."""
    checked_at: Mapped[datetime | None] = mapped_column(default=None)
    """None when the holes could not be checked."""
    check_problem: Mapped[str | None] = mapped_column(default=None)
    added_by: Mapped[str]
    added_at: Mapped[datetime]


class ScriptRuleRow(Base):
    """The admin's rule for custom scripts, one for the workspace."""

    __tablename__ = "training_script_rules"
    __table_args__ = {  # noqa: RUF012 - as SQLAlchemy wants it
        "info": {"projects": "shared: the rule of the workspace, the same for every project"}
    }

    id: Mapped[str] = mapped_column(primary_key=True)
    allowed: Mapped[bool]
    max_gpus: Mapped[int]
    block_from: Mapped[str]
    block_unchecked: Mapped[bool]
    changed_by: Mapped[str]
    changed_at: Mapped[datetime]


class GraderTestRow(Base):
    """One test of the graders of reinforcement tuning (TRN-13). A run may start only with a test
    that passed. The answers of the test are kept, so that a person sees why it failed."""

    __tablename__ = "training_grader_tests"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    test_set_id: Mapped[str]
    test_set_version: Mapped[int]
    test_set_name: Mapped[str]
    dataset_version_id: Mapped[str]
    passed: Mapped[bool]
    problems: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    outcomes: Mapped[list[dict[str, Any]]] = mapped_column(default=list)
    """Each answer with what it should get, what it got, and the reason."""
    judge_models: Mapped[list[str]] = mapped_column(default=list)
    made_by: Mapped[str]
    made_at: Mapped[datetime]


class ToolSetRow(Base):
    """Simulated tools for tool-using agents (TRN-14), as `nx.tools/v1`. A run file names one by
    its ID and digest. Recorded answers hold text of the customer's conversations."""

    __tablename__ = "training_tool_sets"

    id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(index=True)
    line_id: Mapped[str] = mapped_column(index=True)
    name: Mapped[str]
    digest: Mapped[str]
    body: Mapped[str]
    """The canonical JSON of the tool set, from which the digest was taken."""
    dataset_version_id: Mapped[str | None]
    hidden_secrets: Mapped[int]
    notes: Mapped[list[str]] = mapped_column(default=list)
    made_by: Mapped[str]
    made_at: Mapped[datetime]

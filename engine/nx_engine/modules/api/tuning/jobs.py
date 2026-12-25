"""Takes a tuning job through the app, by the same routes as the screens.

A file becomes a dataset, a person approves it where the project wants that, the plan is made, and the run starts.
So the licence gate, the budget, the check for copies of test cases and the decisions of people hold without a
second copy of any of them. The job stores each thing that it has started, and starts nothing twice.

Every step is a call with the rights of whoever takes it: the script that asks how its job is, a person who lets the
job go on, or in the desktop app the app itself, every few seconds.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from datetime import timedelta
from enum import StrEnum
from typing import Any, Final

import sqlalchemy as sa
from pydantic import TypeAdapter

from nx_engine.contracts.datasets import Datasets, VersionState
from nx_engine.contracts.registry import GateOpenError, Gates, GateState, Registry
from nx_engine.contracts.security import Actor, RightRequiredError, Security
from nx_engine.contracts.training import Run, RunState, Training, load_run_file
from nx_engine.core import db, registry
from nx_engine.core.ids import new_id
from nx_engine.core.types import utc_now

from ..agents.inside import AnswerError
from ..models import TuningJobRow
from . import files
from .files_format import Content
from .lines import model_for, settings_of
from .wire import (
    Hyperparameters,
    NewTuningJob,
    NotHereError,
    PairHyperparameters,
    RefusedOrderError,
)

log = logging.getLogger(__name__)

type Ask = Callable[[str, str, object], Any]
"""Asks a route of the app: the method, the address after `/api/v1`, and the body."""

_ACTOR: Final = TypeAdapter(Actor)
_HOLD: Final = timedelta(minutes=2)
WAITS_FOR_A_PERSON: Final = timedelta(days=14)
"""(proposed) After that the job fails, and its author hears of it."""
REGISTERED_WITHIN: Final = timedelta(minutes=10)
MOST_SAID: Final = 50


class TuningStep(StrEnum):
    DATA = "data"
    """The files are read into a dataset."""
    CHECK = "check"
    """The rows are compared with the test cases, and the dataset is closed for good."""
    START = "start"
    """A person approves the dataset, and the run is planned and started."""
    TRAINING = "training"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


ENDED: Final = frozenset({TuningStep.SUCCEEDED, TuningStep.FAILED, TuningStep.CANCELLED})


class _WaitError(Exception):
    """Nothing to do now. With `next_step`, a person has to do it."""

    def __init__(
        self, detail: str = "", next_step: str | None = None, place: str | None = None
    ) -> None:
        super().__init__(detail)
        self.detail, self.next_step, self.place = detail, next_step, place


class _StoppedError(Exception):
    """Somebody has stopped the training, in the app or with `cancel`."""


class _FailedError(Exception):
    def __init__(self, code: str, detail: str, param: str | None = None) -> None:
        super().__init__(detail)
        self.code, self.detail, self.param = code, detail, param


# --- the order ---


def create(line_id: str, order: NewTuningJob) -> TuningJobRow:
    """Raises `RefusedOrderError` for everything that the app would do in another way than the script says."""
    settings = settings_of(line_id)
    method = _method_of(order)
    if order.integrations:
        raise RefusedOrderError(
            "integrations",
            "A script cannot choose where copies of a run go.",
            "Take `integrations` out. A person turns copies to Weights & Biases on in the app, under “API”, on the "
            "page “Copies of runs”.",
            "setting_not_supported",
        )
    model_id = model_for(order.model, settings.names)
    if settings.missing:
        raise RefusedOrderError(
            "training_file",
            f"Nobody has said yet {' and '.join(settings.missing)}. The app needs it, because the terms of a model or "
            "of a source can forbid training.",
            "Say it in the app, under “API”, on the page “Tuning jobs”. Then send the same call again.",
            "origin_unknown",
        )
    wanted = Content.PAIRS if method == "dpo" else Content.CHAT
    for param in ("training_file", "validation_file"):
        if file_id := getattr(order, param):
            _check_file(line_id, param, file_id, wanted)
    asked = order.model_dump(mode="json", exclude_none=True)
    choices = settings.model_dump(
        mode="json", include={"written_by", "writer_model_id", "licence", "target_id"}
    )
    now = utc_now()
    security = registry.get(Security)
    row = TuningJobRow(
        id=f"ftjob-{new_id()}",
        project_id=settings.project_id,
        line_id=line_id,
        asked=asked,
        model_id=model_id,
        choices=choices,
        actor=_ACTOR.dump_python(security.identity.current(), mode="json"),
        step=TuningStep.DATA,
        work={},
        said=_more([], "The files were checked, and the job was made."),
        waits=None,
        error=None,
        created_at=now,
        ended_at=None,
        held_until=None,
    )
    with db.session() as session:
        session.add(row)
        _note("api.tuning_job_made", row, session, model=order.model, model_id=model_id)
    return row


def _method_of(order: NewTuningJob) -> str:
    method = order.method
    if method is None:
        return "supervised"
    if order.hyperparameters is not None:
        raise RefusedOrderError(
            "hyperparameters",
            "The settings stand in two places, in `hyperparameters` and in `method`.",
            "Keep the ones in `method`.",
            "setting_not_valid",
        )
    if method.type == "reinforcement" or method.reinforcement is not None:
        raise RefusedOrderError(
            "method.reinforcement",
            "The graders of OpenAI do not run here, so this job cannot learn from them.",
            "Start reinforcement tuning in the app, with the graders of a test set of this model line.",
            "setting_not_supported",
        )
    other = "dpo" if method.type == "supervised" else "supervised"
    if getattr(method, other) is not None:
        raise RefusedOrderError(
            f"method.{other}",
            f"The method is `{method.type}`, so the settings of `{other}` have no meaning.",
            f"Take `{other}` out, or change `type`.",
            "setting_not_valid",
        )
    return method.type


def settings_asked(order: NewTuningJob) -> Hyperparameters:
    """What the script set. Every value that it left out is `auto`."""
    if order.method and order.method.type == "dpo":
        return (order.method.dpo and order.method.dpo.hyperparameters) or PairHyperparameters()
    if order.method and order.method.supervised:
        return order.method.supervised.hyperparameters or Hyperparameters()
    return order.hyperparameters or Hyperparameters()


def _check_file(line_id: str, param: str, file_id: str, wanted: Content) -> None:
    try:
        file = files.find(line_id, file_id)
    except NotHereError as error:
        raise RefusedOrderError(param, error.detail, error.next_step, "file_not_found") from None
    if file.content != wanted:
        needs = {
            Content.PAIRS: "pairs of a better and a worse answer",
            Content.CHAT: "conversations",
        }
        raise RefusedOrderError(
            param,
            f"This method learns from {needs[wanted]}, and the file has {needs[Content(file.content)]}.",
            "Send the right file, or set `method.type` to the other method.",
            "invalid_file_format",
        )


# --- look ---


def find(line_id: str, job_id: str) -> TuningJobRow:
    with db.read_session() as session:
        row = session.get(TuningJobRow, job_id)
    if row is None or row.line_id != line_id:
        raise NotHereError("tuning job")
    return row


def listed(
    line_id: str, *, after: str | None, limit: int, metadata: Mapping[str, str] | None = None
) -> tuple[Sequence[TuningJobRow], bool]:
    """The newest first, and whether there are more."""
    query = sa.select(TuningJobRow).where(TuningJobRow.line_id == line_id)
    if after:
        query = query.where(TuningJobRow.id < after)
    query = query.order_by(TuningJobRow.id.desc())
    found: list[TuningJobRow] = []
    with db.read_session() as session:
        for row in session.scalars(query):
            has = row.asked.get("metadata") or {}
            if metadata and any(has.get(key) != value for key, value in metadata.items()):
                continue
            found.append(row)
            if len(found) > limit:
                break
    return found[:limit], len(found) > limit


def open_ids() -> Sequence[str]:
    with db.read_session() as session:
        return session.scalars(
            sa.select(TuningJobRow.id)
            .where(TuningJobRow.ended_at.is_(None))
            .order_by(TuningJobRow.id)
        ).all()


# --- go on ---


def advance(job_id: str, ask: Ask) -> None:
    """Take a job as far as it gets now. Somebody else who does the same at this moment is not disturbed."""
    row = _hold(job_id)
    if row is None:
        return
    actor = _ACTOR.validate_python(row.actor)
    try:
        with registry.get(Security).identity.acting_as(actor):
            while TuningStep(row.step) not in ENDED:
                row = _one_step(row, ask)
    except _WaitError as wait:
        _wait(row, wait)
    except _FailedError as error:
        _end(row, TuningStep.FAILED, error)
    except _StoppedError:
        _end(row, TuningStep.CANCELLED)
    finally:
        with db.session() as session:
            session.execute(
                sa.update(TuningJobRow).where(TuningJobRow.id == job_id).values(held_until=None)
            )


def _hold(job_id: str) -> TuningJobRow | None:
    now = utc_now()
    with db.session() as session:
        return session.scalar(
            sa.update(TuningJobRow)
            .where(TuningJobRow.id == job_id, TuningJobRow.ended_at.is_(None))
            .where(sa.or_(TuningJobRow.held_until.is_(None), TuningJobRow.held_until < now))
            .values(held_until=now + _HOLD)
            .returning(TuningJobRow)
        )


def _one_step(row: TuningJobRow, ask: Ask) -> TuningJobRow:
    """Do what the step of the job needs, and return the job in its next step."""
    order = NewTuningJob.model_validate(row.asked)
    match TuningStep(row.step):
        case TuningStep.DATA:
            _read(row, order, ask)
            return _keep(row, step=TuningStep.CHECK, said="The files are in a dataset.")
        case TuningStep.CHECK:
            _close(row, ask)
            return _keep(row, step=TuningStep.START, said="The dataset is ready.")
        case TuningStep.START:
            _start(row, order, ask)
            return _keep(row, step=TuningStep.TRAINING, said="The training has its place.")
        case TuningStep.TRAINING:
            version_id = _result(row)
            row = _keep(
                row,
                said="The new model is a candidate. It answers users after its tests and a decision of a person.",
                version_id=version_id,
            )
            _end(row, TuningStep.SUCCEEDED)
            return find(row.line_id, row.id)
        case ended:
            raise AssertionError(ended)


def _read(row: TuningJobRow, order: NewTuningJob, ask: Ask) -> None:
    training = files.find(row.line_id, order.training_file)
    if "dataset_id" not in row.work:
        name = order.suffix or training.name.rpartition(".")[0] or training.name
        body = {"project_id": row.project_id, "line_id": row.line_id, "name": name[:100]}
        made = _asked(ask, "POST", "/datasets/versions", body)
        row = _keep(row, dataset_id=made["id"])
    path = f"/datasets/versions/{row.work['dataset_id']}"
    parts = [("train", training)]
    if order.validation_file:
        parts.append(("validation", files.find(row.line_id, order.validation_file)))
    for split, file in parts:
        if f"import_{split}" not in row.work:
            settings: dict[str, Any] = {
                "written_by": row.choices["written_by"],
                "model_id": row.choices["writer_model_id"],
                "licence": row.choices["licence"],
                "split": split,
            }
            wanted = {"digest": file.digest, "name": file.name, "settings": settings}
            started = _asked(ask, "POST", f"{path}/imports", wanted)
            row = _keep(row, **{f"import_{split}": started["id"]})
        imports = _asked(ask, "GET", f"{path}/imports")
        [done] = [one for one in imports if one["id"] == row.work[f"import_{split}"]]
        if done["state"] in ("queued", "running", "paused"):
            raise _WaitError
        param = "training_file" if split == "train" else "validation_file"
        if done["state"] != "succeeded":
            raise _FailedError("invalid_file", done["reason"] or "The file was not read.", param)
        if done["skipped"]:
            notes = _asked(ask, "GET", f"/datasets/imports/{done['id']}/notes")["items"]
            first = next(note for note in notes if note["skipped"])
            raise _FailedError(
                "invalid_file", f"Line {first['place']:,} of {file.name}: {first['reason']}", param
            )


def _close(row: TuningJobRow, ask: Ask) -> None:
    dataset_id = row.work["dataset_id"]
    path = f"/datasets/versions/{dataset_id}"
    if registry.get(Datasets).get_version(dataset_id).state is VersionState.FROZEN:
        return
    if "compared" not in row.work:
        _asked(ask, "POST", f"{path}/overlaps/check")
        row = _keep(row, compared=True)
    details = _asked(ask, "GET", path)
    if not details["overlap"]["complete"]:
        raise _WaitError
    if details["blockers"]:
        first = details["blockers"][0]
        raise _WaitError(first["detail"], first["next_step"], path)
    frozen = _asked(ask, "POST", f"{path}/freeze")["version"]["id"]
    if frozen != dataset_id:
        # An earlier job has made the same rows. Our draft is only in the way.
        _asked(ask, "DELETE", path)
        _keep(row, dataset_id=frozen)


def _start(row: TuningJobRow, order: NewTuningJob, ask: Ask) -> None:
    dataset_id = row.work["dataset_id"]
    gates = registry.get(Gates)
    if gate_id := row.work.get("gate_id"):
        gate = gates.get_gate(gate_id)
        if gate.state is GateState.REFUSED:
            why = gate.decision.reason if gate.decision else ""
            raise _FailedError(
                "dataset_refused", f"A person did not approve the dataset. {why}".strip()
            )
    try:
        registry.get(Datasets).require_trainable(dataset_id)
    except GateOpenError as error:
        _keep(row, gate_id=error.gate_id)
        raise _WaitError(error.detail, error.next_step, error.screen_path) from None
    if already := _run_of(row):
        _keep(row, run_id=already.id)
        return
    order_ = _launch(row, order, ask)
    launch = _asked(ask, "POST", "/training/launches", order_)
    [run] = launch["runs"]
    _keep(row, run_id=run["id"])


def _launch(row: TuningJobRow, order: NewTuningJob, ask: Ask) -> dict[str, Any]:
    """The run that fits the order. The plan of the app fills in what the script left out."""
    asked = settings_asked(order)
    settings: dict[str, Any] = {}
    if asked.n_epochs != "auto":
        settings["epochs"] = asked.n_epochs
    if getattr(asked, "beta", "auto") != "auto":
        settings["beta"] = asked.beta  # type: ignore[attr-defined]
    stage = {
        "method": "dpo" if order.method and order.method.type == "dpo" else "sft",
        "dataset_version_id": row.work["dataset_id"],
        "settings": settings,
    }
    choices: dict[str, Any] = {
        "project_id": row.project_id,
        "line_id": row.line_id,
        "name": _name_of(row, order),
        "candidates": [{"model_id": row.model_id}],
        "stages": [stage],
        "target_id": row.choices["target_id"],
    }
    if order.seed is not None:
        choices["seed"] = order.seed
    if asked.batch_size != "auto" or asked.learning_rate_multiplier != "auto":
        planned = _plan(choices, ask)
        spec = load_run_file(planned["run_file"])
        usual = spec.stages[0].settings
        if asked.batch_size != "auto":
            # As many rows at once as the plan thinks fit, and the rest of them one after the other.
            at_once = max(n for n in range(1, usual.batch_size + 1) if asked.batch_size % n == 0)
            settings["batch_size"] = at_once
            settings["gradient_accumulation"] = asked.batch_size // at_once
        if asked.learning_rate_multiplier != "auto":
            settings["learning_rate"] = usual.learning_rate * asked.learning_rate_multiplier
    planned = _plan(choices, ask)
    mine = {f"stages[0].settings.{name}" for name in settings}
    unusual = [it["field"] for it in planned["unusual"]]
    if others := [it for it in unusual if it not in mine]:
        raise _WaitError(
            f"The plan has an unusual value for {others[0]}.",
            "Start this training in the app.",
            None,
        )
    return {
        "choices": choices,
        "confirmed": [planned["digest"]],
        # The author of the script has chosen these values.
        "confirmed_unusual": unusual,
    }


def _plan(choices: Mapping[str, Any], ask: Ask) -> Mapping[str, Any]:
    plan = _asked(ask, "POST", "/training/plan", choices)
    [candidate] = plan["candidates"]
    if plan["blocked"]:
        # The fit check says no, or nobody has done it.
        fit = f"/fit?project={choices['project_id']}&line={choices['line_id']}"
        raise _WaitError(plan["blocked"]["detail"], plan["blocked"]["next_step"], fit)
    if not candidate["can_start"]:
        first = (candidate["problems"] or [{"detail": "The plan says no.", "next_step": ""}])[0]
        raise _WaitError(first["detail"], first["next_step"] or None, "/training")
    found: Mapping[str, Any] = candidate
    return found


def _result(row: TuningJobRow) -> str:
    """The version that came out of the training."""
    run = registry.get(Training).get_run(row.work["run_id"])
    if run.state is RunState.CANCELLED:
        raise _StoppedError
    if run.state is RunState.FAILED:
        raise _FailedError("training_failed", run.reason or "The training failed.")
    if run.state is RunState.PAUSED:
        raise _WaitError(
            run.reason or "Somebody paused the training.",
            run.next_step or "Let it go on.",
            f"/training/runs/{run.id}",
        )
    if run.state is not RunState.SUCCEEDED:
        raise _WaitError
    version = registry.get(Registry).find_by_run(run.id)
    if version is None:
        if run.ended_at is None or utc_now() - run.ended_at < REGISTERED_WITHIN:
            raise _WaitError
        raise _FailedError("no_result", "The training ended, but no version was made of it.")
    return version.id


def cancel(line_id: str, job_id: str, ask: Ask) -> None:
    """The dataset stays, and the best checkpoint of the training too."""
    row = find(line_id, job_id)
    if row.ended_at:
        raise RefusedOrderError(
            None,
            f"This job has ended already: {row.step}.",
            "Make a new one.",
            "job_has_ended",
        )
    if run_id := row.work.get("run_id"):
        _asked_openly(ask, "POST", f"/training/runs/{run_id}/cancel")
    _end(row, TuningStep.CANCELLED)


def pause(line_id: str, job_id: str, ask: Ask, *, on: bool) -> None:
    row = find(line_id, job_id)
    run_id = row.work.get("run_id")
    if row.ended_at or run_id is None:
        raise RefusedOrderError(
            None,
            "Only a training that runs can be paused.",
            "Look at the `status` of the job.",
            "job_not_running",
        )
    _asked_openly(ask, "POST", f"/training/runs/{run_id}/{'pause' if on else 'resume'}")


# --- helpers ---


def _asked(ask: Ask, method: str, path: str, body: object = None) -> Any:
    """What a person can solve makes the job wait. The same call is tried again later."""
    try:
        return ask(method, path, body)
    except AnswerError as error:
        if error.status == 422:
            # The app does not take what the script or the settings say. Waiting would not change that.
            raise _FailedError("refused", f"{error.detail} {error.next_step}".strip()) from None
        if error.status >= 500 or error.code == RightRequiredError.code:
            # Whoever only looks at the job takes it no step further, and says nothing about it.
            raise _WaitError from error
        raise _WaitError(error.detail, error.next_step, None) from None


def _asked_openly(ask: Ask, method: str, path: str) -> None:
    try:
        ask(method, path, None)
    except AnswerError as error:
        raise RefusedOrderError(None, error.detail, error.next_step, "job_not_running") from None


def _run_of(row: TuningJobRow) -> Run | None:
    """The run that this job started just before the engine stopped, and could not write down."""
    runs = registry.get(Training).list_runs(row.line_id)
    name = _name_of(row, NewTuningJob.model_validate(row.asked))
    return next((it for it in runs if it.spec.name == name), None)


def _name_of(row: TuningJobRow, order: NewTuningJob) -> str:
    """No other run has it, because the end of the ID stands in it."""
    return f"{order.suffix or 'Tuning job'} ({row.id[-12:]})"


def _more(
    said: Sequence[dict[str, Any]], message: str, level: str = "info"
) -> list[dict[str, Any]]:
    """The number of an entry is in its ID, so it stays when the oldest ones go."""
    number = said[-1]["number"] + 1 if said else 1
    new = {
        "number": number,
        "at": int(utc_now().timestamp()),
        "level": level,
        "message": message,
    }
    return [*said, new][-MOST_SAID:]


def _keep(
    row: TuningJobRow, *, step: TuningStep | None = None, said: str | None = None, **work: Any
) -> TuningJobRow:
    """Store at once what was done."""
    with db.session() as session:
        stored = session.get_one(TuningJobRow, row.id)
        stored.work = stored.work | work
        stored.waits = None
        if step:
            stored.step = step
        if said:
            stored.said = _more(stored.said, said)
        session.flush()
        session.expunge(stored)
    row.work = stored.work
    return stored


def _wait(row: TuningJobRow, wait: _WaitError) -> None:
    with db.session() as session:
        stored = session.get_one(TuningJobRow, row.id)
        if not wait.next_step:
            stored.waits = None
            return
        now = utc_now()
        waits = {"detail": wait.detail, "next_step": wait.next_step, "place": wait.place}
        before = dict(stored.waits or {})
        since = before.pop("since", None)
        if before == waits and since is not None:
            if now.timestamp() - since < WAITS_FOR_A_PERSON.total_seconds():
                return
            session.expunge(stored)
        else:
            stored.waits = waits | {"since": int(now.timestamp())}
            words = f"The job waits for a person. {wait.detail} {wait.next_step}"
            stored.said = _more(stored.said, words, "warn")
            return
    days = WAITS_FOR_A_PERSON.days
    _end(
        row,
        TuningStep.FAILED,
        _FailedError("nobody_decided", f"Nobody did this within {days} days: {wait.detail}"),
    )


def _end(row: TuningJobRow, step: TuningStep, error: _FailedError | None = None) -> None:
    with db.session() as session:
        stored = session.get_one(TuningJobRow, row.id)
        if stored.ended_at:
            return
        stored.step, stored.ended_at, stored.waits = step, utc_now(), None
        if error:
            stored.error = {
                "code": error.code,
                "message": error.detail,
                "param": error.param,
            }
            stored.said = _more(stored.said, error.detail, "error")
        elif step is TuningStep.CANCELLED:
            stored.said = _more(stored.said, "The job was cancelled.")
        _note(
            "api.tuning_job_ended",
            stored,
            session,
            state=step.value,
            reason=error.detail[:300] if error else None,
        )


def _note(action: str, row: TuningJobRow, session: sa.orm.Session, **more: Any) -> None:
    registry.get(Security).audit.record(
        action,
        "tuning_job",
        row.id,
        {"line_id": row.line_id, **more},
        project_id=row.project_id,
        session=session,
    )

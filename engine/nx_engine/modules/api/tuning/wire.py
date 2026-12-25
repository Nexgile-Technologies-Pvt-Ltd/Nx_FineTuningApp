"""What a script sends and gets, in the words of the API of OpenAI.

The shapes come from the official client, `openai` 3.76.1 for Python. Every field that the app cannot follow is
refused by its name, because a script would otherwise train something else than its author wanted.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Coroutine, Mapping, Sequence
from datetime import datetime
from typing import Annotated, Any, Final, Literal

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from nx_engine.core.errors import AppError, NotFoundError
from nx_engine.core.types import ContractModel
from nx_engine.core.web import as_problem, problem_from

MOST_EPOCHS: Final = 50
MOST_ON_A_PAGE: Final = 100


class RefusedOrderError(AppError):
    """The app does not do what the script wants. `param` names the part of the order."""

    status = 400

    def __init__(self, param: str | None, detail: str, next_step: str, code: str) -> None:
        super().__init__(detail, next_step=next_step, code=f"api.{code}")
        self.param = param


# --- what a script sends ---


class _Sent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Hyperparameters(_Sent):
    batch_size: Literal["auto"] | Annotated[StrictInt, Field(ge=1, le=4096)] = "auto"
    learning_rate_multiplier: (
        Literal["auto"] | Annotated[float, Field(gt=0, le=100, strict=True)]
    ) = "auto"
    n_epochs: Literal["auto"] | Annotated[StrictInt, Field(ge=1, le=MOST_EPOCHS)] = "auto"


class PairHyperparameters(Hyperparameters):
    beta: Literal["auto"] | Annotated[float, Field(gt=0, le=2, strict=True)] = "auto"


class SupervisedChoice(_Sent):
    hyperparameters: Hyperparameters | None = None


class PairChoice(_Sent):
    hyperparameters: PairHyperparameters | None = None


class MethodChoice(_Sent):
    type: Literal["supervised", "dpo", "reinforcement"]
    supervised: SupervisedChoice | None = None
    dpo: PairChoice | None = None
    reinforcement: Any = None


type Metadata = Annotated[
    dict[Annotated[str, Field(max_length=64)], Annotated[str, Field(max_length=512)]],
    Field(max_length=16),
]


class NewTuningJob(_Sent):
    """The order of a tuning job. Fields that the app does not know are refused."""

    model: Annotated[StrictStr, Field(min_length=1, max_length=300)]
    training_file: Annotated[StrictStr, Field(min_length=1, max_length=100)]
    validation_file: Annotated[StrictStr, Field(min_length=1, max_length=100)] | None = None
    method: MethodChoice | None = None
    hyperparameters: Hyperparameters | None = None
    """The older place, from before there was `method`."""
    suffix: Annotated[StrictStr, Field(min_length=1, max_length=64)] | None = None
    seed: Annotated[StrictInt, Field(ge=0, le=2**31 - 1)] | None = None
    metadata: Metadata | None = None
    integrations: list[Any] | None = None


# --- what a script gets ---


class TuningFile(ContractModel):
    id: str
    object: Literal["file"] = "file"
    bytes: int
    created_at: int
    filename: str
    purpose: Literal["fine-tune"] = "fine-tune"
    status: Literal["processed"] = "processed"
    expires_at: int
    status_details: None = None


class TuningFilePage(ContractModel):
    object: Literal["list"] = "list"
    data: Sequence[TuningFile]
    first_id: str | None
    last_id: str | None
    has_more: bool


class TuningFileDeleted(ContractModel):
    id: str
    object: Literal["file"] = "file"
    deleted: Literal[True] = True


class TuningJobError(ContractModel):
    code: str
    message: str
    param: str | None = None


class TuningJob(ContractModel):
    """`status` is one of those of OpenAI, or `paused` while somebody has paused the training."""

    id: str
    object: Literal["fine_tuning.job"] = "fine_tuning.job"
    model: str
    created_at: int
    finished_at: int | None
    fine_tuned_model: str | None
    """The ID of the new version. It is a candidate, and answers users only after its release."""
    organization_id: str
    status: Literal[
        "validating_files", "queued", "running", "paused", "succeeded", "failed", "cancelled"
    ]
    training_file: str
    validation_file: str | None
    result_files: Sequence[str] = ()
    trained_tokens: int | None
    hyperparameters: dict[str, int | float | str]
    method: dict[str, Any]
    seed: int
    estimated_finish: int | None
    integrations: Sequence[str] = ()
    metadata: dict[str, str] | None
    error: TuningJobError | None


class TuningJobPage(ContractModel):
    object: Literal["list"] = "list"
    data: Sequence[TuningJob]
    has_more: bool


class TuningEvent(ContractModel):
    id: str
    object: Literal["fine_tuning.job.event"] = "fine_tuning.job.event"
    created_at: int
    level: Literal["info", "warn", "error"]
    message: str
    type: Literal["message", "metrics"] = "message"
    data: dict[str, int | float | str | None] | None = None


class TuningEventPage(ContractModel):
    object: Literal["list"] = "list"
    data: Sequence[TuningEvent]
    has_more: bool


class TuningCheckpoint(ContractModel):
    id: str
    object: Literal["fine_tuning.job.checkpoint"] = "fine_tuning.job.checkpoint"
    created_at: int
    fine_tuned_model_checkpoint: str
    fine_tuning_job_id: str
    step_number: int
    metrics: dict[str, int | float]


class TuningCheckpointPage(ContractModel):
    object: Literal["list"] = "list"
    data: Sequence[TuningCheckpoint]
    first_id: str | None
    last_id: str | None
    has_more: bool


# --- errors ---

_KINDS: Final = {401: "authentication_error", 403: "permission_error", 429: "rate_limit_error"}


class AsOpenAI(APIRoute):
    """An error is an object `error` with a `message`, where the official client looks for it."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        answer = super().get_route_handler()

        async def handle(request: Request) -> Response:
            try:
                return await answer(request)
            except RequestValidationError as error:
                wrong = wrong_part(error.errors())
                return _answer_for(wrong, as_problem(wrong).model_dump())
            except Exception as error:
                # Also the errors of other modules, which are of no common class.
                if (known := problem_from(error)) is None:
                    raise
                return _answer_for(error, json.loads(bytes(known.body)))

        return handle


def wrong_part(found: Sequence[Any]) -> RefusedOrderError:
    """The first part that is wrong, in a sentence."""
    first = found[0]
    place = [str(it) for it in first["loc"] if it not in ("body", "query", "path")]
    # A choice between "auto" and a number names both ways. The script wrote one place.
    names = [it for it in place if it.isidentifier() and it not in ("auto", "int", "float")]
    param = ".".join(names) or None
    if first["type"] == "extra_forbidden":
        return RefusedOrderError(
            param,
            f"The app does not know the setting `{param}`.",
            "Take it out. The guide “Tuning jobs of OpenAI” lists every setting that the app follows.",
            "setting_not_supported",
        )
    said = "; ".join(dict.fromkeys(str(it["msg"]) for it in found if it["loc"] == first["loc"]))
    if first["type"] == "missing":
        return RefusedOrderError(param, f"`{param}` is missing.", "Send it too.", "setting_missing")
    return RefusedOrderError(
        param,
        f"`{param}` is not valid: {said}." if param else f"The call is not valid: {said}.",
        "Change it, and send the call again.",
        "setting_not_valid",
    )


def _answer_for(error: Exception, found: Mapping[str, Any]) -> Response:
    code, status = str(found["code"]), int(found["status"])
    return JSONResponse(
        {
            "error": {
                "message": f"{found['detail']} {found['next_step']}".strip(),
                "type": _KINDS.get(status, "invalid_request_error"),
                "param": getattr(error, "param", None),
                "code": code.rpartition(".")[2] if isinstance(error, RefusedOrderError) else code,
            }
        },
        status_code=status,
        # The client sends a call again after 409, although nothing has changed. This header stops it.
        headers={"x-should-retry": "false"} if status < 429 else None,
    )


class NotHereError(NotFoundError):
    def __init__(self, what: str) -> None:
        super().__init__(
            f"There is no {what} with this ID in this model line.",
            next_step="Compare the ID, and the ID of the model line in the address.",
            code="api.tuning_not_found",
        )


def seconds(moment: datetime | None) -> int | None:
    return None if moment is None else int(moment.timestamp())

"""Says in plain words what went wrong at a service. Never with text from the service, because
that can repeat the prompt."""

from __future__ import annotations

from nx_engine.contracts.llm import ServiceError
from nx_engine.modules.llm.wire import Trouble

_WORDS: dict[str, tuple[str, str]] = {
    "service_busy": (
        "{name} is too busy and did not take the request, also after several tries.",
        "Try again later, or lower the number of calls at the same time.",
    ),
    "service_too_slow": (
        "{name} did not answer in time.",
        "Try again, or allow a longer wait.",
    ),
    "service_failed": (
        "{name} has a problem of its own.",
        "Try again later, or pick another model.",
    ),
    "no_connection": (
        "The app could not reach {name}.",
        "Check the network connection and the address of the service.",
    ),
    "connection_lost": (
        "The connection to {name} broke before the answer was complete.",
        "Try again.",
    ),
    "answer_not_readable": (
        "{name} answered with something that the app cannot read.",
        "Check the address and the kind of the connection.",
    ),
    "key_not_accepted": (
        "{name} did not accept the key, or the key may not use this model.",
        "Check the key in Model catalogue, under “Connections”.",
    ),
    "money_used_up": (
        "The account at {name} has no money left, or reached its limit.",
        "Raise the limit at the service, or pick another model.",
    ),
    "model_not_found": (
        "{name} does not know this model, or your account may not use it.",
        "Check the name of the model in Model catalogue, under “Connections”.",
    ),
    "text_too_long": (
        "{name} says that the text is too long for this model.",
        "Shorten the text, or pick a model with a longer context.",
    ),
    "request_not_accepted": (
        "{name} did not accept the request.",
        "Pick another model for this step. If it happens with each model, report it.",
    ),
    "answer_refused": (
        "The model, or a filter of {name}, declined to answer this text.",
        "Change the text, or pick another model.",
    ),
    "answer_stopped": (
        "{name} stopped the answer for a reason of its own.",
        "Try again, or pick another model.",
    ),
    "answer_not_in_schema": (
        "The answer did not have the wanted form, also after {tries} tries.",
        "Pick a stronger model for this step, or ask for a simpler form.",
    ),
}


def explain(trouble: Trouble, name: str) -> ServiceError:
    return service_error(
        trouble.code, name, http_status=trouble.http_status, service_code=trouble.service_code
    )


def service_error(
    code: str, name: str, *, http_status: int | None = None, service_code: str = "", tries: int = 1
) -> ServiceError:
    detail, next_step = _WORDS[code]
    detail = detail.format(name=name, tries=tries)
    if service_code:
        detail += f" It calls this “{service_code}”."
    return ServiceError(code=code, detail=detail, next_step=next_step, http_status=http_status)

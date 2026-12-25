"""Custom Model Import of Amazon Bedrock.

Bedrock copies the files from the bucket into a store of its own, and loads the model when
somebody asks it. It shows no digest of its own copy. So the check compares the files in the
bucket, and whether Bedrock still has the same import.
https://docs.aws.amazon.com/bedrock/latest/userguide/invoke-imported-model.html
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Generator, Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from nx_engine.modules.serving.outside.aws import Aws, as_json, attempt, explained, is_gone, missing
from nx_engine.modules.serving.outside.base import (
    Answer,
    Cancelled,
    Copy,
    PackageFile,
    PlaceError,
    PlaceUnreachableError,
    Question,
    RefusedThereError,
    Sent,
    StoppedError,
    WholeAnswer,
)
from nx_engine.modules.serving.outside.s3 import Folder
from nx_engine.modules.serving.outside.settings import BedrockSettings

LOOK_EVERY = 15.0
"""Seconds. An import takes minutes."""
JOB, MODEL = "import job", "imported model"
MADE_AT, TRY = "imported at", "import"
QUESTIONS = {"v1/chat/completions", "v1/completions"}  # llm: names, makes no call
_OWN_FIELDS = ("model", "stream")
"""Bedrock takes the model and the way of the answer from the call itself."""
_METRICS = "amazon-bedrock-invocationMetrics"
_NOT_READY = "ModelNotReadyException"


class Bedrock:
    def __init__(
        self,
        aws: Aws,
        settings: BedrockSettings,
        *,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        self._aws = aws
        self._settings = settings
        self._pause = pause

    def close(self) -> None:
        self._aws.close()

    def _folder(self, copy: Copy) -> Folder:
        return Folder(self._aws, self._settings.bucket, self._settings.folder, copy.name)

    def _call(self, call: str, **more: Any) -> Any:
        return self._aws.call("bedrock", call, "Amazon Bedrock", **more)

    # --- before ---

    def missing_rights(self) -> Sequence[str]:
        return missing(
            lambda: Folder(self._aws, self._settings.bucket, self._settings.folder, "-").exists(),
            lambda: self._call("list_imported_models", maxResults=1),
            lambda: self._call("list_model_import_jobs", maxResults=1),
        )

    # --- sending ---

    def send(
        self, copy: Copy, files: Sequence[PackageFile], sent: Sent, is_cancelled: Cancelled
    ) -> None:
        self._folder(copy).send(copy, files, sent, is_cancelled)

    def start(self, copy: Copy, is_cancelled: Cancelled) -> None:
        if MODEL in copy.things:
            return
        if JOB not in copy.things:
            # Amazon does not take a name twice, also when the first import has failed.
            number = copy.notes.setdefault(TRY, "1")
            name = copy.name if number == "1" else f"{copy.name}-{number}"
            made = self._call(
                "create_model_import_job",
                # The same question once more, after the app was closed, makes no second import.
                clientRequestToken=name,
                jobName=name,
                importedModelName=name,
                roleArn=self._settings.service_role,
                modelDataSource={"s3DataSource": {"s3Uri": self._folder(copy).address}},
                importedModelTags=[{"key": "nx-version", "value": copy.version_id}],
            )
            copy.things[JOB] = made["jobArn"]
            copy.save()
        while True:
            job = self._call("get_model_import_job", jobIdentifier=copy.things[JOB])
            if job["status"] == "Completed":
                break
            if job["status"] == "Failed":
                del copy.things[JOB]  # The next try makes a new one.
                copy.notes[TRY] = str(int(copy.notes.get(TRY, "1")) + 1)
                copy.save()
                raise RefusedThereError(
                    "Amazon Bedrock could not import the model. It says: "
                    f"{str(job.get('failureMessage') or 'nothing')[:500]}",
                    next_step="If it is about the files in the bucket, look at the rights of the "
                    f"role {self._settings.service_role}. Then try again.",
                )
            if is_cancelled():
                raise StoppedError
            self._pause(LOOK_EVERY)
        model = self._call("get_imported_model", modelIdentifier=job["importedModelArn"])
        copy.things[MODEL] = model["modelArn"]
        copy.notes[MADE_AT] = str(model["creationTime"])
        copy.save()

    # --- questions ---

    @contextmanager
    def ask(self, copy: Copy, question: Question) -> Generator[Answer]:
        if question.operation not in QUESTIONS:
            raise RefusedThereError(
                "Amazon Bedrock only answers questions.",
                next_step="Ask the same version here for this.",
            )
        body = {k: v for k, v in question.body.items() if k not in _OWN_FIELDS}
        if not question.in_pieces:
            body.pop("stream_options", None)
        call = "invoke_model_with_response_stream" if question.in_pieces else "invoke_model"
        try:
            answer = self._aws.call(
                "bedrock-runtime",  # llm: the answer goes back through the door of the app
                call,
                "Amazon Bedrock",
                modelId=copy.things[MODEL],
                body=as_json(body),
                accept="application/json",
                contentType="application/json",
            )
        except PlaceError as error:
            raise _not_ready(error) from None
        content = answer["body"]
        try:
            if question.in_pieces:
                yield _Pieces(content)
            else:
                yield WholeAnswer(status=200, data=_without_metrics(content.read()))
        finally:
            content.close()

    # --- comparing ---

    def differences(self, copy: Copy, is_cancelled: Cancelled) -> Sequence[str]:
        found = self._folder(copy).differences(copy, is_cancelled)
        if MODEL not in copy.things:
            return found
        try:
            model = self._call("get_imported_model", modelIdentifier=copy.things[MODEL])
        except PlaceError as error:
            if not is_gone(error):
                raise
            return [*found, "Amazon Bedrock does not have this model any more."]
        if (
            model["modelArn"] != copy.things[MODEL]
            or str(model["creationTime"]) != copy.notes[MADE_AT]
        ):
            found.append("Amazon Bedrock has another import under this name.")
        return found

    # --- removing ---

    def remove(self, copy: Copy) -> Sequence[str]:
        left = []
        if (job := copy.things.get(JOB)) and MODEL not in copy.things:
            left += self._after_the_job(copy, job)
            if left:
                return left  # The import still reads the files.
        if MODEL in copy.things:
            why = attempt(
                lambda: self._call("delete_imported_model", modelIdentifier=copy.things[MODEL])
            )
            if why is None:
                del copy.things[MODEL]
                copy.things.pop(JOB, None)
                copy.save()
            else:
                left.append(f"The imported model {copy.things[MODEL]} ({why})")
        return [*left, *self._folder(copy).remove(copy)]

    def _after_the_job(self, copy: Copy, job: str) -> list[str]:
        """Bedrock has no way to stop an import."""
        found: Any = {}

        def look() -> None:
            found.update(self._call("get_model_import_job", jobIdentifier=job))

        why = attempt(look)
        if found.get("status") == "Completed":
            copy.things[MODEL] = found["importedModelArn"]
        elif why is not None:
            return [f"The import {job} and all files ({why})"]
        elif found.get("status") == "InProgress":
            return [
                f"The import {job} and all files. It still runs, and Amazon cannot stop an import. "
                "Remove this copy again when it has ended."
            ]
        else:
            del copy.things[JOB]  # It has failed, or Amazon has forgotten it.
        return []


class _Pieces:
    """The events of Amazon, as OpenAI's interface sends them."""

    status = 200
    kind = "text/event-stream"

    def __init__(self, events: Any) -> None:
        self._events = events

    def pieces(self) -> Iterator[bytes]:
        from botocore.exceptions import EventStreamError  # egress: the name of an error

        try:
            for event in self._events:
                if (data := event.get("chunk", {}).get("bytes")) is not None:
                    yield b"data: " + _without_metrics(data).strip() + b"\n\n"
                elif event:
                    name = next(iter(event))
                    raise PlaceError(f"Amazon Bedrock broke off this answer ({name}).")
        except EventStreamError as error:
            raise explained(error, "bedrock", "Amazon Bedrock") from None
        yield b"data: [DONE]\n\n"


def _without_metrics(data: bytes) -> bytes:
    """Bedrock adds figures of its own to the last piece."""
    if _METRICS.encode() not in data:
        return data
    try:
        found = json.loads(data)
    except ValueError:
        return data
    if isinstance(found, dict):
        found.pop(_METRICS, None)
    return as_json(found)


def _not_ready(error: PlaceError) -> PlaceError:
    if error.code_there != _NOT_READY:
        return error
    ready = PlaceUnreachableError(
        "Amazon Bedrock loads the model now, because nobody asked it for a while.",
        next_step="Try again in a minute.",
    )
    ready.code_there = _NOT_READY
    return ready


def is_loading(error: PlaceError) -> bool:
    return error.code_there == _NOT_READY

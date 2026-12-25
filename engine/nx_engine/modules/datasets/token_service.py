"""Shows rows as tokens, and counts the tokens of a whole version in the background.

The totals are the result of a job, and its key says what was counted. So nothing is counted
twice, and a changed draft, another model or another length limit is a new question.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nx_engine.contracts.catalogue import Catalogue, LocalModel
from nx_engine.contracts.compute import Compute, ComputeError, PackKind, PackState
from nx_engine.contracts.datasets import DatasetRow, Datasets, DatasetsError, Split
from nx_engine.contracts.training import Settings
from nx_engine.core import jobs, registry
from nx_engine.core.types import PageRequest
from nx_engine.modules.datasets.model_tokenizer import FILES, ModelTokenizer
from nx_engine.modules.datasets.token_preview import Form, Preparer, Preview, Totals

if TYPE_CHECKING:
    from nx_engine.modules.datasets.service import DatasetsService

JOB = "datasets.count_tokens"
DEFAULT_LIMIT: int = Settings.model_fields["max_length"].default
"""The length limit of a new training."""

TRAINED_ON = (Split.TRAIN, Split.VALIDATION)
_SECONDS_FOR_MARKS = 60

_FIND_MARKS = """
import json, sys
from types import SimpleNamespace
from trl.chat_template_utils import get_training_chat_template
with open(sys.argv[1], encoding="utf-8") as file:
    model = SimpleNamespace(chat_template=json.load(file))
try:
    found = get_training_chat_template(model, require_prefix_preservation=False)
except ValueError:
    found = None
with open(sys.argv[2], "w", encoding="utf-8") as file:
    json.dump(found, file)
"""
"""The call of `marked_template` in `nx_trainer/torch_backend.py`, without PyTorch and the model."""


class NoChatTemplateError(DatasetsError):
    code = "datasets.no_chat_template"
    status = 409


@dataclass(frozen=True, slots=True)
class Marks:
    """How the answers of a conversation are found."""

    template: str | None
    """The model's own template with marks around the answers, from the training pack."""
    exact: bool
    why_not: str | None = None

    @property
    def fingerprint(self) -> str:
        return _sha(json.dumps([self.template, self.exact]))


@dataclass(frozen=True, slots=True)
class Look:
    preview: Preview
    exact: bool
    why_not: str | None


@dataclass(frozen=True, slots=True)
class Count:
    """The totals of a version for one model and one length limit."""

    job: jobs.Job | None
    totals: Mapping[Form, Totals]
    is_current: bool
    """False when the draft or the model has changed since."""
    rows: int
    """How many rows a training reads now."""


class Tokens:
    def __init__(
        self,
        datasets: DatasetsService,
        catalogue: Callable[[], Catalogue],
        compute: Callable[[], Compute],
    ) -> None:
        self._datasets = datasets
        self._catalogue = catalogue
        self._marks = MarkFinder(compute)

    def look(self, version_id: str, row_id: str, model_id: str, limit: int) -> Look:
        """Raises `RowHiddenError` for a blind test case."""
        self._datasets.require_visible(row_id)
        row = self._datasets.trails.details(version_id, row_id).row
        preparer, marks = self._preparer(model_id)
        try:
            preview = preparer.look(row, limit)
        except Exception as error:
            raise _in_words(error) or error from None
        exact, why_not = _exactness(preparer.tokenizer, marks)
        return Look(preview, exact, why_not)

    def count(self, version_id: str, model_id: str, limit: int) -> Count:
        """The newest totals for this question, also when something has changed since."""
        version = self._datasets.get_version(version_id)
        rows = sum(version.rows_by_split.get(split, 0) for split in TRAINED_ON)
        question = {"version_id": version_id, "model_id": model_id, "limit": limit}
        page = PageRequest(limit=200)
        found = next(
            (
                job
                for job in jobs.find(page, kind=JOB, project_id=version.project_id).items
                if question.items() <= job.payload.items()
            ),
            None,
        )
        if found is None:
            return Count(None, {}, is_current=False, rows=rows)
        totals = {
            Form(form): Totals(**values)
            for form, values in (found.result or {}).get("totals", {}).items()
        }
        state = self._state(version_id, self._files(model_id))
        return Count(found, totals, is_current=found.payload["state"] == state, rows=rows)

    def start(self, version_id: str, model_id: str, limit: int) -> Count:
        version = self._datasets.get_version(version_id)
        files = self._files(model_id)
        state = self._state(version_id, files)
        _, marks = self._preparer(model_id)
        job_id = jobs.submit(
            JOB,
            {
                "version_id": version_id,
                "model_id": model_id,
                "limit": limit,
                "state": state,
                "folder": str(files.folder),
                "marks": marks.template,
            },
            version.project_id,
            title=f"Count tokens of {version.dataset_name}, version {version.number}"[:200],
            key=_sha(f"{version_id} {model_id} {limit} {state} {marks.fingerprint}"),
        )
        if jobs.get(job_id).state in (jobs.JobState.FAILED, jobs.JobState.CANCELLED):
            jobs.start_again(job_id)
        return self.count(version_id, model_id, limit)

    def _state(self, version_id: str, files: LocalModel) -> str:
        """Changes with the rows of a draft and with the files of the tokenizer."""
        with self._datasets.reading() as session:
            changes = self._datasets.find(session, version_id)[0].changes
        return f"{changes} {_digest(files)}"

    def _files(self, model_id: str) -> LocalModel:
        """Raises `ModelNotOnThisComputerError`, which says how to get the model."""
        return self._catalogue().local_files(model_id)

    def _preparer(self, model_id: str) -> tuple[Preparer, Marks]:
        files = self._files(model_id)
        tokenizer = _tokenizer(str(files.folder), _digest(files))
        marks = self._marks.of(tokenizer.default_template)
        return Preparer(tokenizer, marks.template), marks


class MarkFinder:
    """Asks the training pack for a copy of a chat template that marks the answers.

    The training library ships such copies for the templates it knows. The worker for Apple
    Silicon does without them, and so does the worker for a template that nobody knows.
    """

    def __init__(self, compute: Callable[[], Compute]) -> None:
        self._compute = compute
        self._known: dict[tuple[str, str], str | None] = {}
        self._one_at_a_time = threading.Lock()

    def of(self, template: str | None) -> Marks:
        if template is None:
            return Marks(None, exact=True)
        packs = {pack.kind: pack.state for pack in self._compute().packs()}
        if packs.get(PackKind.TRAINER) is not PackState.READY:
            if packs.get(PackKind.TRAINER_MLX) is PackState.READY:
                return Marks(None, exact=True)
            return Marks(None, exact=False, why_not="The training pack is not installed here.")
        try:
            with self._one_at_a_time:
                return Marks(self._ask(template), exact=True)
        except (ComputeError, OSError, ValueError):
            return Marks(None, exact=False, why_not="The training pack gave no answer.")

    def _ask(self, template: str) -> str | None:
        compute = self._compute()
        key = (compute.require_pack(PackKind.TRAINER).version, _sha(template))
        if key not in self._known:
            with tempfile.TemporaryDirectory(prefix="nx-marks-") as name:
                folder = Path(name)
                question, answer = folder / "template.json", folder / "marked.json"
                question.write_text(json.dumps(template), encoding="utf-8")
                program = compute.start_program(
                    PackKind.TRAINER,
                    "python",
                    ["-I", "-c", _FIND_MARKS, str(question), str(answer)],
                    folder=folder,
                    log=folder / "log.txt",
                    used_by="The token preview of a dataset",
                )
                until = time.monotonic() + _SECONDS_FOR_MARKS
                while program.is_running() and time.monotonic() < until:
                    time.sleep(0.05)
                program.end()
                self._known[key] = json.loads(answer.read_text(encoding="utf-8"))
        return self._known[key]


def _exactness(tokenizer: ModelTokenizer, marks: Marks) -> tuple[bool, str | None]:
    if not tokenizer.is_exact:
        return False, "The training library puts this older tokenizer together in its own way."
    return marks.exact, marks.why_not


def _in_words(error: Exception) -> DatasetsError | None:
    """The worker's own failure as an error of the app."""
    if getattr(error, "code", None) == "no_chat_template":
        return NoChatTemplateError(
            str(getattr(error, "message", error)), next_step=str(getattr(error, "next_step", ""))
        )
    return None


@lru_cache(maxsize=2)
def _tokenizer(folder: str, digest: str) -> ModelTokenizer:
    """Reading one takes up to a second. `digest` tells a changed file from the old one."""
    return ModelTokenizer(Path(folder))


def _digest(files: LocalModel) -> str:
    return _sha(json.dumps([files.files.get(name) for name in FILES]))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


# --- The job ---------------------------------------------------------------------------------------


@jobs.handler(JOB, title="Count the tokens of a dataset", retries=1)
def count_tokens(job: jobs.Running, payload: dict[str, Any]) -> dict[str, Any]:
    """Prepare every row as the training does. This runs in the process of the job."""
    version_id: str = payload["version_id"]
    total = job.in_engine(_how_many, version_id)
    job.progress(0, total)
    preparer = Preparer(ModelTokenizer(Path(payload["folder"])), payload["marks"])
    found: Mapping[Form, Totals] = {}
    try:
        for done, so_far in preparer.count(job.in_engine(_rows, version_id), payload["limit"]):
            found = so_far
            job.progress(done, total)
    except Exception as error:
        words = _in_words(error)
        if words is None:
            raise
        raise jobs.JobFailedError(words.detail, next_step=words.next_step) from error
    return {"totals": {form.value: asdict(totals) for form, totals in found.items()}}


def _how_many(version_id: str) -> int:
    version = registry.get(Datasets).get_version(version_id)
    return sum(version.rows_by_split.get(split, 0) for split in TRAINED_ON)


def _rows(version_id: str) -> Iterator[tuple[Split, DatasetRow]]:
    datasets = registry.get(Datasets)
    for split in TRAINED_ON:
        for row in datasets.iter_rows(version_id, split=split):
            # The trail of a row plays no part here, and there can be many of them.
            yield split, replace(row, citations=(), teacher=None)

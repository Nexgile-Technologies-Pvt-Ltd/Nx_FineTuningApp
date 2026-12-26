"""What the client can do, one class for each part of the app.

The names of the routes stand here as they stand in the reference, with `{}` for an ID. A test
compares each of them with the app, and `tools/make_types.py` reads them to know which types are needed.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast
from urllib.parse import quote

from ._http import NotReached, NxError, Refused
from .client import Client, DecisionNeeded, DidNotSucceed

if TYPE_CHECKING:
    from .types import (
        DatasetVersionDetails,
        DatasetVersionView,
        Document,
        EvaluationRun,
        ExportView,
        GateReport,
        GateSummary,
        GateView,
        JobInfo,
        LaunchChoices,
        LaunchDetail,
        LaunchOptions,
        LaunchPlan,
        LineChoices,
        ModelLineView,
        ProjectView,
        ReleaseCheck,
        RunView,
        TestSet,
        VersionDetail,
        VersionSummary,
    )

    # `list` is a method of the classes below, so it is no type there.
    Runs = list[RunView]
    TestSets = list[TestSet]

T = TypeVar("T")

HIDDEN = 0.5
"""The share of the test rows that nobody sees, not even the script (proposed)."""
_UNTIL_THERE_IS_A_VERSION = 900.0
"""Seconds (proposed). The app reads every byte of the result for it, and stores it in a safe place."""

TRIES = 5
"""How often one file is sent, or a dataset is frozen, before this gives up (proposed)."""


class _Group:
    def __init__(self, client: Client) -> None:
        self._nx = client

    def _call(self, method: str, route: str, /, *ids: str, **more: Any) -> Any:
        return self._nx.call(method, _filled(route, ids), **more)

    def _pages(self, route: str, /, *ids: str, **query: object) -> Iterator[Any]:
        return self._nx.pages(_filled(route, ids), **query)

    def _wait(self, route: str, *ids: str, part: str | None = None) -> Any:
        return self._nx.wait(_filled(route, ids), part)


def _filled(route: str, ids: tuple[str, ...]) -> str:
    """An ID is one part of an address, whatever stands in it."""
    if any(not one for one in ids):
        raise NxError("An ID is empty.", next_step="Look where it comes from.")
    return route.format(*(quote(one, safe="") for one in ids))


class Projects(_Group):
    def list(self, *, archived: bool = False) -> Iterator[ProjectView]:
        return self._pages("/projects", archived=archived)

    def get(self, project_id: str) -> ProjectView:
        return cast("ProjectView", self._call("GET", "/projects/{}", project_id))

    def create(self, name: str, *, owner: str, business_unit: str = "Not given") -> ProjectView:
        body = {"name": name, "owner_name": owner, "business_unit": business_unit}
        return cast("ProjectView", self._call("POST", "/projects", body=body))


class Lines(_Group):
    """A model line is one ability, such as sorting claims. Datasets, runs and versions belong to it."""

    def list(self, project_id: str, *, archived: bool = False) -> Iterator[ModelLineView]:
        return self._pages("/projects/{}/lines", project_id, archived=archived)

    def get(self, line_id: str) -> ModelLineView:
        return cast("ModelLineView", self._call("GET", "/projects/lines/{}", line_id))

    def create(self, project_id: str, name: str, *, task: str, owner: str) -> ModelLineView:
        """`task` says in one sentence what the model has to do."""
        body = {"name": name, "task_description": task, "owner_name": owner}
        return cast(
            "ModelLineView", self._call("POST", "/projects/{}/lines", project_id, body=body)
        )


class Documents(_Group):
    def list(self, project_id: str, **query: object) -> Iterator[Document]:
        return self._pages("/sources/documents", project_id=project_id, **query)

    def upload(
        self, project_id: str, folder: str | Path, *, take: Callable[[Path], bool] | None = None
    ) -> JobInfo:
        """Send a folder, or one file, and wait until the app has made documents of it.

        `take` can leave files out: it gets the path of each one. A file whose connection breaks is
        sent again from its beginning. The app keeps only whole files, so half a document is never
        read. The app reads the text of each document after that: its `state` says when it is ready.
        """
        place = Path(folder)
        files = [place] if place.is_file() else sorted(p for p in place.rglob("*") if p.is_file())
        files = [file for file in files if take is None or take(file)]
        if not files:
            raise NxError(f"There is no file to send in {place}.", next_step="Check the path.")
        batch = self._call("POST", "/sources/uploads", body={"project_id": project_id})
        ids = batch["source_id"], batch["batch_id"]
        for number, file in enumerate(files, 1):
            name = file.name if file == place else file.relative_to(place).as_posix()
            self._nx.say(f"File {number} of {len(files)}: {name}")
            self._send(ids, file, name)
        job = self._call("POST", "/sources/uploads/{}/{}/finish", *ids)
        return self._nx.wait_for_job(job["job_id"])

    def _send(self, ids: tuple[str, str], file: Path, name: str) -> None:
        for tries_left in reversed(range(TRIES)):
            try:
                with file.open("rb") as content:
                    self._call("PUT", "/sources/uploads/{}/{}/file", *ids, data=content, path=name)
                return
            except NotReached as error:
                if not tries_left:
                    raise
                self._nx.say(f"{error.detail} Sending {name} again.")
                self._nx.ask_patiently("/core/health")


class Datasets(_Group):
    def list(
        self, *, project_id: str | None = None, line_id: str | None = None
    ) -> Iterator[DatasetVersionView]:
        return self._pages("/datasets/versions", project_id=project_id, line_id=line_id)

    def get(self, dataset_id: str) -> DatasetVersionView:
        return self.details(dataset_id)["version"]

    def details(self, dataset_id: str) -> DatasetVersionDetails:
        """The dataset with what keeps it from being frozen, who uses it, and rows in both parts."""
        return cast("DatasetVersionDetails", self._call("GET", "/datasets/versions/{}", dataset_id))

    def from_file(
        self,
        line_id: str,
        file: str | Path,
        *,
        written_by: Literal["people", "model", "in_file"],
        licence: str,
        model_id: str | None = None,
        name: str | None = None,
        shares: Mapping[str, float] | None = None,
        freeze: bool = True,
    ) -> DatasetVersionView:
        """Make a dataset of a file, split it, look for rows that are in both parts, and freeze it.

        `written_by` says who wrote the answers, because the terms of a model may forbid training
        with them. `licence` says what allows you to use the data. `shares` is, for example,
        `{"train": 65, "validation": 10, "test": 25}`. Nothing can change a frozen dataset.
        """
        path = Path(file)
        line = Lines(self._nx).get(line_id)
        with path.open("rb") as content:
            stored = self._call("POST", "/datasets/files", data=content, name=path.name)
        new = {"project_id": line["project_id"], "line_id": line_id, "name": name or path.stem}
        dataset_id: str = self._call("POST", "/datasets/versions", body=new)["id"]
        settings = {"written_by": written_by, "licence": licence, "model_id": model_id}
        body = {"digest": stored["digest"], "name": path.name, "settings": settings}
        started = self._call("POST", "/datasets/versions/{}/imports", dataset_id, body=body)
        self._nx.wait_for_job(started["job_id"])
        split = {"shares": dict(shares)} if shares else {}
        parts = self._call("POST", "/datasets/versions/{}/split", dataset_id, body=split)
        rows = ", ".join(f"{count} {part}" for part, count in parts["rows"].items())
        self._nx.say(f"Rows: {rows}")
        for warning in parts["warnings"]:
            self._nx.say(warning)
        self.check_overlaps(dataset_id)
        return self.freeze(dataset_id) if freeze else self.get(dataset_id)

    def check_overlaps(self, dataset_id: str) -> DatasetVersionDetails:
        """Look for rows for training that are in the test part too, and wait for the answer."""
        self._call("POST", "/datasets/versions/{}/overlaps/check", dataset_id)
        path = _filled("/datasets/versions/{}", (dataset_id,))
        found = self._nx.wait(path, until=lambda dataset: dataset["overlap"]["complete"])
        return cast("DatasetVersionDetails", found)

    def freeze(self, dataset_id: str) -> DatasetVersionView:
        """Close it for good. When the same content is frozen already, you get that dataset."""
        for tries_left in reversed(range(TRIES)):
            try:
                done = self._call("POST", "/datasets/versions/{}/freeze", dataset_id)
                return cast("DatasetVersionView", done["version"])
            except Refused as error:
                # After an import the app still works on the dataset for a moment. When it names
                # nothing that a person has to do, trying again is enough.
                busy = error.code == "datasets.version_not_ready"
                if not tries_left or not busy or self.details(dataset_id)["blockers"]:
                    raise
                time.sleep(1)
        raise AssertionError("the last try ends in one of the two ways above")


class Training(_Group):
    def options(self, line_id: str) -> LaunchOptions:
        """The models, datasets and computers to choose from, and what the app suggests."""
        project_id = Lines(self._nx).get(line_id)["project_id"]
        query = {"project_id": project_id, "line_id": line_id}
        return cast("LaunchOptions", self._call("GET", "/training/options", **query))

    def choices(
        self, line_id: str, dataset_id: str, *, model_id: str | None = None, name: str | None = None
    ) -> LaunchChoices:
        """The choices for one run. Without `model_id` it is the model that the app suggests.
        Change what you like in the answer, then give it to `plan` and `start`."""
        project_id = Lines(self._nx).get(line_id)["project_id"]
        options = self.options(line_id)
        if not model_id and not options["suggested"]:
            raise NxError(
                "The app suggests no model for this line.",
                next_step="Download a model in the app, or say which one with `model_id`.",
            )
        return {
            "project_id": project_id,
            "line_id": line_id,
            "name": name or "Started by a script",
            "candidates": [{"model_id": model_id or options["suggested"][0]}],
            "stages": [{"dataset_version_id": dataset_id}],
            "target_id": options["targets"][0]["id"],
        }

    def plan(self, choices: LaunchChoices) -> LaunchPlan:
        """What would run, how long and at what cost. Nothing starts."""
        return cast("LaunchPlan", self._call("POST", "/training/plan", body=choices))

    def start(self, choices: LaunchChoices, *, wait_for_decision: bool = False) -> Runs:
        """Start what the plan says can start.

        When a person has to decide first, for example about the dataset, this raises
        `DecisionNeeded`. With `wait_for_decision` it waits until somebody has.
        """
        if wait_for_decision:
            launch = Decisions(self._nx).when_approved(
                choices["project_id"], lambda: self._launch(choices)
            )
        else:
            launch = self._launch(choices)
        return [self.get(run["id"]) for run in launch["runs"]]

    def _launch(self, choices: LaunchChoices) -> LaunchDetail:
        order = self.order(choices)
        return cast("LaunchDetail", self._call("POST", "/training/launches", body=order))

    def order(self, choices: LaunchChoices) -> dict[str, Any]:
        """What starts these choices: `call("POST", "/training/launches", ...)`. Raises an error when the plan has
        nothing that can start."""
        plan = self.plan(choices)
        if problem := plan["blocked"]:
            raise NxError(problem["detail"], next_step=problem["next_step"])
        if not plan["can_start"]:
            problems = [one for candidate in plan["candidates"] for one in candidate["problems"]]
            detail = " ".join(one["detail"] for one in problems) or "Nothing can start."
            raise NxError(detail, next_step=" ".join(one["next_step"] for one in problems))
        confirmed = [one["digest"] for one in plan["candidates"] if one["can_start"]]
        return {"choices": choices, "confirmed": confirmed}

    def get(self, run_id: str) -> RunView:
        return cast("RunView", self._call("GET", "/training/runs/{}", run_id))

    def list(self, line_id: str) -> Runs:
        return cast("Runs", self._call("GET", "/training/runs", line_id=line_id))

    def wait(self, run_id: str) -> RunView:
        """Wait for the end of a run. Raises `DidNotSucceed` when it did not end well."""
        run = self._wait("/training/runs/{}", run_id)
        if run["state"] != "succeeded":
            raise DidNotSucceed(run["name"], run)
        return cast("RunView", run)

    def cancel(self, run_id: str) -> RunView:
        """Stop for good. The best checkpoint so far is kept."""
        return cast("RunView", self._call("POST", "/training/runs/{}/cancel", run_id))

    def run(
        self,
        line_id: str,
        dataset_id: str,
        *,
        model_id: str | None = None,
        name: str | None = None,
        wait_for_decision: bool = True,
    ) -> VersionSummary:
        """Train one model, wait for it, and return the new version."""

        def start() -> Runs:
            return self.start(self.choices(line_id, dataset_id, model_id=model_id, name=name))

        if wait_for_decision:
            project_id = Lines(self._nx).get(line_id)["project_id"]
            [started] = Decisions(self._nx).when_approved(project_id, start)
        else:
            [started] = start()
        self._nx.say(f"Training {started['model_name']}")
        self.wait(started["id"])
        return self._version_of(started["id"])

    def _version_of(self, run_id: str) -> VersionSummary:
        """The app makes the version from the files of the run. That takes a while after the end of the run."""
        end = time.monotonic() + _UNTIL_THERE_IS_A_VERSION
        while (version := next(Versions(self._nx).list(run_id=run_id), None)) is None:
            if time.monotonic() > end:
                raise NxError(
                    "The run ended well, but the app has made no version of it yet.",
                    next_step="Open the run in the app and look what it says.",
                )
            time.sleep(1)
        return version


class Versions(_Group):
    def list(
        self,
        *,
        project_id: str | None = None,
        line_id: str | None = None,
        run_id: str | None = None,
    ) -> Iterator[VersionSummary]:
        query = {"project_id": project_id, "line_id": line_id, "run_id": run_id}
        return self._pages("/registry/versions", **query)

    def get(self, version_id: str) -> VersionDetail:
        return cast("VersionDetail", self._call("GET", "/registry/versions/{}", version_id))

    def ask_for_release(self, version_id: str) -> GateView:
        """Ask whether this version may answer real users. A person decides."""
        return cast("GateView", self._call("POST", "/registry/versions/{}/release", version_id))

    def export(self, version_id: str, file: str | Path) -> ExportView:
        """Save a version as one ZIP file, with its weights, its datasets and its tests."""
        made = self._call("POST", "/registry/versions/{}/export", version_id, body={})
        self._call("GET", "/registry/exports/{}/file", made["id"], save_to=file)
        return cast("ExportView", made)


class Tests(_Group):
    def choices(self, line_id: str) -> LineChoices:
        """What can be tested: `models` can be compared with, and `frontier` is the one that is chosen."""
        return cast("LineChoices", self._call("GET", "/evaluation/lines/{}", line_id))

    def compare_with(self, line_id: str, model_id: str) -> None:
        """Choose the model that every version of this line has to keep up with."""
        self._call("PUT", "/evaluation/lines/{}/frontier", line_id, body={"model_id": model_id})

    def sets(self, line_id: str) -> TestSets:
        found = self._call("GET", "/evaluation/test-sets", line_id=line_id)
        return [entry["test_set"] for entry in found["items"]]

    def set_from_dataset(self, dataset_id: str, *, hide: float = HIDDEN) -> TestSet:
        """The test set of a frozen dataset. It is made once, and the same one is used after that.

        `hide` is the share of cases that nobody sees. They show how a version does with questions
        that nobody has looked at. A second set with other hidden cases would spoil that.
        """
        dataset = Datasets(self._nx).get(dataset_id)
        line_id = dataset["line_id"]
        if line_id is None:
            raise NxError(
                "This dataset belongs to no model line.", next_step="Choose one that does."
            )
        name = f"{dataset['dataset_name']} {dataset['number']}, test rows"
        for one in self.sets(line_id):
            if one["name"] == name:
                return one
        body = {
            "line_id": line_id,
            "name": name,
            "dataset_version_id": dataset_id,
            "hide": {"share": hide} if hide else None,
        }
        return cast("TestSet", self._call("POST", "/evaluation/test-sets/from-dataset", body=body))

    def safety_set(self, line_id: str) -> TestSet:
        """The public safety cases that the app comes with. A release needs them."""
        return cast("TestSet", self._call("POST", "/evaluation/lines/{}/safety-set", line_id))

    def start(self, test_set: TestSet, version_id: str) -> EvaluationRun:
        """Start to test a version, with the hidden cases too. Their number of uses is limited."""
        body = {
            "test_set_id": test_set["id"],
            "subject": {"version_id": version_id},
            "include_blind": test_set["blind_cases"] > 0,
        }
        return cast("EvaluationRun", self._call("POST", "/evaluation/runs", body=body))

    def wait(self, run_id: str) -> EvaluationRun:
        """Wait for the end of a test. Raises `DidNotSucceed` when it stopped before that."""
        run = self._wait("/evaluation/runs/{}", run_id, part="run")
        if run["state"] != "succeeded":
            raise DidNotSucceed("The test", run)
        return cast("EvaluationRun", run)

    def result(self, version_id: str) -> GateReport:
        """May this version be released? With a result for each rule."""
        return cast("GateReport", self._call("GET", "/evaluation/versions/{}/gate", version_id))

    def check(self, version_id: str, *, asked_by: str = "", wait: bool = True) -> ReleaseCheck:
        """Run every test that a release of this version needs, with the test sets of its line.

        A test that has a result, or that another script has started, does not run twice. So with
        `wait=False` this starts the tests, and the same call later brings the result.
        """
        body = {"trigger": asked_by}
        check = self._call("POST", "/evaluation/versions/{}/check", version_id, body=body)
        if wait and not check["finished"]:
            self._nx.say(check["summary"])
            path = _filled("/evaluation/versions/{}/check", (version_id,))
            check = self._nx.wait(path, until=lambda now: now["finished"])
        return cast("ReleaseCheck", check)

    def run(
        self,
        version_id: str,
        dataset_id: str,
        *,
        compare_with: str | None = None,
        hide: float = HIDDEN,
    ) -> GateReport:
        """Test a version with the rows it has never seen and with the safety cases, and wait.

        `compare_with` is the model that it has to keep up with. It stays chosen for the line.
        """
        line_id = Versions(self._nx).get(version_id)["line_id"]
        if compare_with:
            self.compare_with(line_id, compare_with)
        for test_set in (self.set_from_dataset(dataset_id, hide=hide), self.safety_set(line_id)):
            self._nx.say(f"Testing with “{test_set['name']}”")
            self.wait(self.start(test_set, version_id)["id"])
        return self.result(version_id)


class Decisions(_Group):
    """What a person has to decide. A script can ask and wait. The app stores who decided and why."""

    def list(self, project_id: str, *, state: str = "open") -> Iterator[GateSummary]:
        return self._pages("/registry/gates", project_id=project_id, state=state)

    def get(self, gate_id: str) -> GateView:
        """The question with its evidence, its problems, and what changed since the last time."""
        return cast("GateView", self._call("GET", "/registry/gates/{}", gate_id))

    def decide(self, gate: GateView, *, approve: bool, reason: str) -> GateView:
        """Send the answer of a person who has read `gate`.

        When something changed since the question was read, the app refuses the answer.
        """
        body = {"seen": gate["seen"], "approve": approve, "reason": reason}
        return cast(
            "GateView", self._call("POST", "/registry/gates/{}/decision", gate["id"], body=body)
        )

    def when_approved(self, project_id: str, work: Callable[[], T]) -> T:
        """Do something. When a person has to decide first, wait for that, and do it then."""
        found = True
        while True:
            try:
                return work()
            except DecisionNeeded as needed:
                # Somebody may have decided in this moment, so one look without a question is no end.
                before, found = found, self._wait_for(project_id, needed)
                if not (before or found):
                    raise

    def _wait_for(self, project_id: str, needed: DecisionNeeded) -> bool:
        """False when the list has no such question."""
        waiting = [one for one in self.list(project_id) if one["title"] in needed.detail]
        for one in waiting:
            self._nx.say(f"Waiting for a person to decide: {one['title']}")
            path = _filled("/registry/gates/{}", (one["id"],))
            gate = self._nx.wait(path, until=lambda gate: gate["state"] != "open")
            if gate["state"] != "approved":
                reason = (gate["decision"] or {}).get("reason") or "No reason is given."
                raise DidNotSucceed(f"{gate['title']}: {gate['state']}", {"reason": reason})
            self._nx.say(f"Approved: {one['title']}")
        return bool(waiting)


class Jobs(_Group):
    def list(self, *, project_id: str | None = None, state: str | None = None) -> Iterator[JobInfo]:
        """`state` is one of the states, or `active` or `ended`."""
        return self._pages("/core/jobs", project_id=project_id, state=state)

    def get(self, job_id: str) -> JobInfo:
        return cast("JobInfo", self._call("GET", "/core/jobs/{}", job_id))

    def wait(self, job_id: str) -> JobInfo:
        return self._nx.wait_for_job(job_id)

    def cancel(self, job_id: str) -> JobInfo:
        return cast("JobInfo", self._call("POST", "/core/jobs/{}/cancel", job_id))

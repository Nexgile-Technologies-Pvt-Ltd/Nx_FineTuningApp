from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from ..nx_finetuning import (
    Client,
    DecisionNeeded,
    DidNotSucceed,
    KeyMissing,
    NotReached,
    NxError,
    Refused,
    VersionMismatch,
)
from .conftest import KEY, Answer, App, Call, Clock, refusal


def job(state: str, **more: object) -> dict[str, object]:
    return {
        "id": "j1",
        "title": "Reading the file",
        "state": state,
        "done": "5",
        "total": "9",
        **more,
    }


def test_a_call_brings_the_key_and_reads_the_answer(app: App, nx: Client) -> None:
    app.answers["GET /projects"] = {"items": [], "next_cursor": None}
    assert nx.call("GET", "/projects", archived=True, text=None, state=["a", "b"]) == {
        "items": [],
        "next_cursor": None,
    }
    [call] = app.calls
    assert call.headers["authorization"] == f"Bearer {KEY}"
    assert call.query == {"archived": ["true"], "state": ["a", "b"]}


def test_a_refusal_has_the_code_and_the_next_step(app: App, nx: Client) -> None:
    app.answers["GET /projects/p1"] = refusal(404, "projects.not_found", "No project.", "Look.")
    with pytest.raises(Refused, match=r"^No project\.\nLook\.$") as caught:
        nx.projects.get("p1")
    assert (caught.value.status, caught.value.code) == (404, "projects.not_found")


def test_an_id_stays_one_part_of_the_address(app: App, nx: Client) -> None:
    app.answers["GET /projects/..%2Fsecurity%3Fa"] = {"id": "x"}
    assert nx.projects.get("../security?a")["id"] == "x"
    with pytest.raises(NxError, match="An ID is empty"):
        nx.projects.get("")


def test_a_list_goes_on_with_the_next_page(app: App, nx: Client) -> None:
    pages = {None: (["a", "b"], "2"), "2": (["c"], "3"), "3": ([], None)}

    def page(call: Call) -> dict[str, object]:
        items, following = pages[call.query.get("cursor", [None])[0]]
        return {"items": items, "next_cursor": following}

    app.answers["GET /projects"] = page
    found = nx.projects.list()
    assert next(found) == "a"  # type: ignore[comparison-overlap]
    assert len(app.calls) == 1, "the next page waits until somebody wants it"
    assert list(found) == ["b", "c"]  # type: ignore[comparison-overlap]
    assert len(app.calls) == 3


def test_too_many_calls_wait_as_long_as_the_app_says(app: App, nx: Client, clock: Clock) -> None:
    slow = refusal(429, "api.too_fast")
    slow.headers["Retry-After"] = "7"
    app.answers["POST /projects"] = [slow, slow, Answer(201, {"id": "p1"})]
    assert nx.projects.create("Claims", owner="Sample Owner")["id"] == "p1"
    assert clock.pauses == [7, 7]
    assert [call.json["name"] for call in app.calls] == ["Claims"] * 3


# --- waiting ------------------------------------------------------------------------------------


def test_waiting_for_a_job(app: App, nx: Client, clock: Clock, said: list[str]) -> None:
    states = [job("queued"), job("running"), job("running"), job("succeeded")]
    app.answers["GET /core/jobs/j1"] = [Answer(200, state) for state in states]
    assert nx.jobs.wait("j1")["state"] == "succeeded"
    assert said == ["Reading the file: queued, 5 of 9", "Reading the file: running, 5 of 9"]
    assert len(clock.pauses) == 3


def test_work_that_does_not_end_well(app: App, nx: Client) -> None:
    app.answers["GET /core/jobs/j1"] = job(
        "failed", reason="The disk is full.", next_step="Free it."
    )
    with pytest.raises(
        DidNotSucceed, match=r"Reading the file: The disk is full\.\nFree it\."
    ) as it:
        nx.jobs.wait("j1")
    assert it.value.work["state"] == "failed"


def test_the_connection_breaks_while_waiting_and_the_wait_goes_on(
    app: App, nx: Client, clock: Clock, said: list[str]
) -> None:
    app.answers["GET /core/jobs/j1"] = job("running")

    def outage() -> None:
        """The app goes away after the second look, and is back four looks later."""
        if len(clock.pauses) == 2:
            app.stop()
        if len(clock.pauses) == 6:
            app.answers["GET /core/jobs/j1"] = job("succeeded")
            app.start()

    clock.after_pause = outage
    assert nx.jobs.wait("j1")["state"] == "succeeded"
    [lost] = [text for text in said if "The work goes on" in text]
    assert "failed" in lost
    assert said[-1] == "The app answers again."


@pytest.mark.parametrize(
    "broken",
    [
        Answer(200, job("running"), breaks_off=True),
        Answer(503, b"<html>upstream is away</html>"),
        Answer(502, b""),
    ],
)
def test_half_an_answer_and_a_server_that_starts_again_do_not_end_a_wait(
    app: App, nx: Client, broken: Answer
) -> None:
    app.answers["GET /core/jobs/j1"] = [broken, broken, Answer(200, job("succeeded"))]
    assert nx.jobs.wait("j1")["state"] == "succeeded"


def test_a_wait_without_any_answer_ends_some_day(app: App, clock: Clock) -> None:
    nx = Client(app.address, key=KEY, patience=60)
    app.stop()
    with pytest.raises(NotReached, match="Check that the app runs"):
        nx.jobs.wait("j1")
    assert 40 < sum(clock.pauses) <= 60


def test_a_refusal_ends_a_wait(app: App, nx: Client) -> None:
    app.answers["GET /core/jobs/j1"] = refusal(401, "api.key_ended", "The key has ended.")
    with pytest.raises(Refused, match="The key has ended"):
        nx.jobs.wait("j1")


# --- versions -----------------------------------------------------------------------------------


@pytest.mark.parametrize("refused", ["core.route_not_found", "core.invalid_request"])
@pytest.mark.parametrize(
    ("server", "advice"),
    [
        ("0.0.4", "Install nx-finetuning 0.0, which fits this server. Or update the server to 0.1"),
        ("0.3.1", "Install nx-finetuning 0.3, which fits this server. You get it from the page"),
    ],
)
def test_a_server_of_another_version_does_not_know_a_call(
    app: App, nx: Client, server: str, advice: str, refused: str
) -> None:
    app.answers["GET /core/health"] = {"status": "ok", "version": server}
    app.answers["GET /projects/p1"] = refusal(404, refused, "The engine has no such address.")
    with pytest.raises(VersionMismatch) as caught:
        nx.projects.get("p1")
    assert f"The server has the version {server}, and this package was made for 0.1." in str(
        caught.value
    )
    assert advice in str(caught.value)


def test_a_server_that_fits_says_itself_what_is_wrong(app: App, nx: Client) -> None:
    with pytest.raises(Refused) as caught:
        nx.call("GET", "/nothing")
    assert type(caught.value) is Refused


def test_a_newer_server_may_send_more(app: App, nx: Client) -> None:
    app.answers["GET /projects/p1"] = {"id": "p1", "name": "Claims", "colour": "blue"}
    assert nx.projects.get("p1")["name"] == "Claims"


# --- the address and the key ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("given", "clean"),
    [
        ("https://nx.example/", "https://nx.example"),
        ("https://nx.example/api/v1", "https://nx.example"),
        ("https://nx.example/models/", "https://nx.example/models"),
        (" http://localhost:17861 ", "http://localhost:17861"),
        ("http://[::1]:17861", "http://[::1]:17861"),
    ],
)
def test_an_address_as_people_type_it(given: str, clean: str) -> None:
    assert Client(given, key=KEY).address == clean


@pytest.mark.parametrize(
    ("given", "why"),
    [
        ("http://nx.example", "could read the key"),
        ("http://localhost.nx.example", "could read the key"),
        ("http://10.0.0.5:8000", "could read the key"),
        ("nx.example", "is not an address"),
        ("file:///etc/passwd", "is not an address"),
        ("https://me:secret@nx.example", "holds a name"),
        ("https://nx.example/?a=b", "holds a name"),
    ],
)
def test_an_address_that_is_refused(given: str, why: str) -> None:
    with pytest.raises(NxError, match=why):
        Client(given, key=KEY)


def test_the_key_does_not_follow_to_another_address(app: App, nx: Client) -> None:
    other = App()
    try:
        app.answers["GET /projects/p1"] = Answer(
            302, b"", {"Location": f"{other.address}/api/v1/core/health"}
        )
        with pytest.raises(NotReached, match="sends to another address"):
            nx.projects.get("p1")
        assert other.calls == []
    finally:
        other.stop()


def test_a_call_to_this_computer_uses_no_proxy(
    app: App, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    proxy = App()
    try:
        monkeypatch.setenv("http_proxy", proxy.address)
        monkeypatch.setenv("no_proxy", "")
        app.answers["GET /projects/p1"] = {"id": "p1"}
        assert Client(app.address, key=KEY).projects.get("p1")["id"] == "p1"
        assert proxy.calls == []
    finally:
        proxy.stop()


def test_the_key_comes_from_the_environment_or_from_the_secret_store(
    app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = {("nx-finetuning", app.address): "from-the-store"}
    store = SimpleNamespace(get_password=lambda service, name: kept.get((service, name)))
    monkeypatch.setitem(sys.modules, "keyring", store)
    app.answers["GET /projects/p1"] = {}
    Client(app.address).projects.get("p1")
    monkeypatch.setenv("NX_API_KEY", " from-the-environment\n")
    Client(app.address).projects.get("p1")
    assert [call.headers["authorization"] for call in app.calls] == [
        "Bearer from-the-store",
        "Bearer from-the-environment",
    ]
    monkeypatch.delenv("NX_API_KEY")
    with pytest.raises(KeyMissing, match=r"There is no key for https://nx.example"):
        Client("https://nx.example")


def test_without_a_secret_store_the_message_says_what_to_do(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setitem(sys.modules, "keyring", None)
    with pytest.raises(KeyMissing, match="set the variable NX_API_KEY, or run: nxft login"):
        Client()


def test_the_key_is_in_no_text(app: App, nx: Client) -> None:
    app.stop()
    with pytest.raises(NotReached) as caught:
        nx.projects.get("p1")
    for text in (str(caught.value), repr(caught.value), repr(nx), repr(nx._connection)):
        assert KEY not in text


# --- files ----------------------------------------------------------------------------------------


def test_half_a_file_is_not_left_behind(app: App, nx: Client, tmp_path: Path) -> None:
    app.answers["POST /registry/versions/v1/export"] = {"id": "e1", "files": [], "left_out": []}
    whole = b"PK" * 5000
    app.answers["GET /registry/exports/e1/file"] = [
        Answer(200, whole, breaks_off=True),
        Answer(200, whole),
    ]
    with pytest.raises(NotReached):
        nx.versions.export("v1", tmp_path / "model.zip")
    assert list(tmp_path.iterdir()) == []
    nx.versions.export("v1", tmp_path / "model.zip")
    assert (tmp_path / "model.zip").read_bytes() == whole


def test_a_folder_is_sent_and_a_file_that_breaks_off_is_sent_again(
    app: App, nx: Client, said: list[str], tmp_path: Path
) -> None:
    (tmp_path / "rules").mkdir()
    (tmp_path / "rules" / "meals.txt").write_text("SAMPLE meals")
    (tmp_path / "travel.txt").write_text("SAMPLE travel")
    app.answers["POST /sources/uploads"] = {"source_id": "s1", "batch_id": "b1"}
    away, arrived = Answer(503, b""), Answer(204)
    app.answers["PUT /sources/uploads/s1/b1/file"] = [arrived, away, arrived]
    app.answers["POST /sources/uploads/s1/b1/finish"] = {"job_id": "j1"}
    app.answers["GET /core/jobs/j1"] = job("succeeded")
    assert nx.documents.upload("p1", tmp_path)["state"] == "succeeded"
    sent = app.called("PUT /sources/uploads/s1/b1/file")
    assert [(call.query["path"], call.body) for call in sent] == [
        (["rules/meals.txt"], b"SAMPLE meals"),
        (["travel.txt"], b"SAMPLE travel"),
        (["travel.txt"], b"SAMPLE travel"),
    ]
    assert any(text.endswith("Sending travel.txt again.") for text in said)


def test_a_file_that_never_arrives_is_given_up(app: App, nx: Client, tmp_path: Path) -> None:
    (tmp_path / "travel.txt").write_text("SAMPLE travel")
    app.answers["POST /sources/uploads"] = {"source_id": "s1", "batch_id": "b1"}
    app.answers["PUT /sources/uploads/s1/b1/file"] = Answer(503, b"")
    with pytest.raises(NotReached):
        nx.documents.upload("p1", tmp_path / "travel.txt")
    assert len(app.called("PUT /sources/uploads/s1/b1/file")) == 5


def test_a_folder_without_files(nx: Client, app: App, tmp_path: Path) -> None:
    with pytest.raises(NxError, match="There is no file"):
        nx.documents.upload("p1", tmp_path)
    assert app.calls == []


# --- a person decides -------------------------------------------------------------------------------


def training(app: App, *gates: str) -> None:
    """A line whose first start needs a decision. `gates` are the states of the question, one after the other."""
    choice = {"project_id": "p1", "line_id": "l1"}
    app.answers["GET /projects/lines/l1"] = {"id": "l1", "project_id": "p1"}
    app.answers["GET /training/options"] = {"suggested": ["m1"], "targets": [{"id": "local"}]}
    app.answers["POST /training/plan"] = {
        "blocked": None,
        "can_start": True,
        "candidates": [{"digest": "d1", "can_start": True}],
    }
    needed = "This step needs a decision first: Approve the dataset Claims."
    app.answers["POST /training/launches"] = [
        refusal(409, "registry.gate_open", needed, "Decide."),
        Answer(201, choice | {"runs": [{"id": "r1"}]}),
    ]
    summary = {"id": "g1", "title": "Approve the dataset Claims"}
    other = {"id": "g2", "title": "Approve the source Archive"}
    app.answers["GET /registry/gates"] = {"items": [other, summary], "next_cursor": None}
    app.answers["GET /registry/gates/g1"] = [
        Answer(200, summary | {"state": state, "decision": {"reason": "Too few rows"}})
        for state in gates
    ]
    run = {"id": "r1", "name": "Run", "state": "succeeded", "model_name": "Sample model"}
    app.answers["GET /training/runs/r1"] = run
    app.answers["GET /registry/versions"] = {"items": [{"id": "v1"}], "next_cursor": None}


def test_a_run_waits_for_the_decision_of_a_person(app: App, nx: Client, said: list[str]) -> None:
    training(app, "open", "open", "approved")
    assert nx.training.run("l1", "d1")["id"] == "v1"
    assert "Waiting for a person to decide: Approve the dataset Claims" in said
    assert "Approved: Approve the dataset Claims" in said
    assert len(app.called("POST /training/launches")) == 2
    assert app.called("GET /registry/gates/g2") == [], "another question is not waited for"


def test_the_version_comes_a_moment_after_the_end_of_the_run(
    app: App, nx: Client, clock: Clock
) -> None:
    training(app, "approved")
    there = app.answers["GET /registry/versions"]
    app.answers["GET /registry/versions"] = [
        *[Answer(200, {"items": [], "next_cursor": None})] * 3,
        Answer(200, there),
    ]
    assert nx.training.run("l1", "d1")["id"] == "v1"
    assert len(app.called("GET /registry/versions")) == 4


def test_a_run_that_never_gets_a_version_says_so(app: App, nx: Client, clock: Clock) -> None:
    training(app, "approved")
    app.answers["GET /registry/versions"] = {"items": [], "next_cursor": None}
    with pytest.raises(NxError, match="has made no version of it yet"):
        nx.training.run("l1", "d1")


@pytest.mark.parametrize("route", ["GET /training/options", "POST /training/plan"])
def test_each_step_may_need_the_decision(app: App, nx: Client, route: str) -> None:
    training(app, "approved")
    needed = "This step needs a decision first: Approve the dataset Claims."
    refused = refusal(409, "registry.gate_open", needed)
    app.answers[route] = [refused, Answer(200, app.answers[route])]
    app.answers["POST /training/launches"] = {"runs": [{"id": "r1"}]}
    assert nx.training.run("l1", "d1")["id"] == "v1"
    assert len(app.called("GET /registry/gates")) == 1


def test_somebody_was_faster_than_the_wait(app: App, nx: Client) -> None:
    training(app)
    app.answers["GET /registry/gates"] = {"items": [], "next_cursor": None}
    assert nx.training.run("l1", "d1")["id"] == "v1"


def test_a_question_that_nobody_can_find(app: App, nx: Client) -> None:
    training(app)
    app.answers["GET /registry/gates"] = {"items": [], "next_cursor": None}
    app.answers["POST /training/launches"] = refusal(409, "registry.gate_open")
    with pytest.raises(DecisionNeeded):
        nx.training.run("l1", "d1")
    assert len(app.called("POST /training/launches")) == 2


def test_a_person_says_no(app: App, nx: Client) -> None:
    training(app, "open", "refused")
    with pytest.raises(DidNotSucceed, match="Approve the dataset Claims: refused: Too few rows"):
        nx.training.run("l1", "d1")
    assert len(app.called("POST /training/launches")) == 1


def test_a_script_that_does_not_want_to_wait(app: App, nx: Client) -> None:
    training(app, "open")
    with pytest.raises(DecisionNeeded, match="needs a decision first"):
        nx.training.run("l1", "d1", wait_for_decision=False)


def test_a_plan_that_cannot_start_says_why(app: App, nx: Client) -> None:
    training(app)
    blocked = {"detail": "The fit check says no.", "next_step": "Do it again.", "code": "x"}
    candidate = {"can_start": False, "problems": [blocked]}
    for plan in (
        {"blocked": blocked, "can_start": False, "candidates": []},
        {"blocked": None, "can_start": False, "candidates": [candidate]},
    ):
        app.answers["POST /training/plan"] = plan
        with pytest.raises(NxError, match=r"The fit check says no\.\nDo it again\."):
            nx.training.run("l1", "d1")
    assert app.called("POST /training/launches") == []


def test_a_dataset_that_the_app_still_works_on_is_frozen_a_moment_later(
    app: App, nx: Client, clock: Clock
) -> None:
    busy = refusal(409, "datasets.version_not_ready", "The draft was changed.")
    app.answers["GET /datasets/versions/d1"] = {"version": {}, "blockers": []}
    app.answers["POST /datasets/versions/d1/freeze"] = [
        busy,
        Answer(200, {"version": {"id": "d1"}}),
    ]
    assert nx.datasets.freeze("d1")["id"] == "d1"
    assert clock.pauses == [1]
    app.answers["POST /datasets/versions/d1/freeze"] = busy
    with pytest.raises(Refused):
        nx.datasets.freeze("d1")
    assert len(app.called("POST /datasets/versions/d1/freeze")) == 2 + 5


def test_a_dataset_that_needs_a_person_is_not_tried_again(app: App, nx: Client) -> None:
    app.answers["GET /datasets/versions/d1"] = {"blockers": [{"detail": "Rows overlap."}]}
    app.answers["POST /datasets/versions/d1/freeze"] = refusal(409, "datasets.version_not_ready")
    with pytest.raises(Refused):
        nx.datasets.freeze("d1")
    assert len(app.called("POST /datasets/versions/d1/freeze")) == 1


def test_the_test_set_of_a_dataset_is_made_only_once(app: App, nx: Client) -> None:
    dataset = {"id": "d1", "dataset_name": "Claims", "number": 2, "line_id": "l1"}
    app.answers["GET /datasets/versions/d1"] = {"version": dataset}
    made: list[dict[str, object]] = []

    def make(call: Call) -> dict[str, object]:
        made.append({"id": "t1", "name": call.json["name"]})
        return made[-1]

    app.answers["GET /evaluation/test-sets"] = lambda call: {
        "items": [{"test_set": one, "line_name": "SAMPLE"} for one in made]
    }
    app.answers["POST /evaluation/test-sets/from-dataset"] = make
    first, second = nx.tests.set_from_dataset("d1"), nx.tests.set_from_dataset("d1")
    assert first == second
    [call] = app.called("POST /evaluation/test-sets/from-dataset")
    assert call.json["hide"] == {"share": 0.5}

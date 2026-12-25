from __future__ import annotations

import argparse
import io
import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from ..nx_finetuning import cli
from .conftest import KEY, Answer, App, Call, Clock, refusal


@pytest.fixture(autouse=True)
def ready(app: App, clock: Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NX_API_URL", app.address)
    monkeypatch.setenv("NX_API_KEY", KEY)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], str]:
    """The secret store of the computer, played by a dict."""
    kept: dict[tuple[str, str], str] = {}
    monkeypatch.setitem(
        sys.modules,
        "keyring",
        SimpleNamespace(
            get_password=lambda service, name: kept.get((service, name)),
            set_password=lambda service, name, key: kept.update({(service, name): key}),
            delete_password=lambda service, name: kept.pop((service, name)),
        ),
    )
    monkeypatch.delenv("NX_API_KEY")
    return kept


def types_in(monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


def commands(parser: argparse.ArgumentParser, *words: str) -> Iterator[tuple[str, ...]]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, made in action.choices.items():
                yield (*words, name)
                yield from commands(made, *words, name)


ALL = [(), *commands(cli.parser())]


@pytest.mark.parametrize("words", ALL, ids=" ".join)
def test_each_command_has_help(words: tuple[str, ...], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as ended:
        cli.main([*words, "--help"])
    assert ended.value.code == 0
    text = capsys.readouterr().out
    assert "exit codes:" in text
    assert "--json" in text
    assert "None" not in text, "a command without a sentence of its own"


def test_a_command_that_is_typed_wrongly(capsys: pytest.CaptureFixture[str]) -> None:
    for words in (
        [],
        ["nothing"],
        ["train", "l1"],
        ["projects", "create", "x"],
        ["status", "--jso"],
    ):
        with pytest.raises(SystemExit) as ended:
            cli.main(words)
        assert ended.value.code == cli.TYPED_WRONG
    assert "usage: nxft" in capsys.readouterr().err


def test_a_list_for_people_and_for_programs(app: App, capsys: pytest.CaptureFixture[str]) -> None:
    rows = [
        {"id": "p1", "name": "Claims\n\x1b[31mred", "owner_name": "Sample Owner"},
        {"id": "p22", "name": "Letters", "owner_name": None},
    ]
    app.answers["GET /projects"] = {"items": rows, "next_cursor": None}
    assert cli.main(["projects", "list"]) == cli.DONE
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["PROJECT_ID", "NAME", "OWNER"]
    assert lines[2].split() == ["p22", "Letters", "-"]
    assert lines[2].index("Letters") == lines[0].index("NAME")
    assert len(lines) == 3 and "\x1b" not in lines[1], (
        "a name cannot break the table or the terminal"
    )
    for words in (["--json", "projects", "list"], ["projects", "list", "--json"]):
        assert cli.main(words) == cli.DONE
        assert json.loads(capsys.readouterr().out) == rows


def test_an_empty_list(app: App, capsys: pytest.CaptureFixture[str]) -> None:
    app.answers["GET /projects"] = {"items": [], "next_cursor": None}
    assert cli.main(["projects", "list"]) == cli.DONE
    assert capsys.readouterr() == ("", "Nothing found.\n")
    assert cli.main(["projects", "list", "--json"]) == cli.DONE
    assert capsys.readouterr().out == "[]\n"


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        (refusal(404, "projects.not_found"), cli.NO),
        (refusal(409, "registry.gate_open"), cli.A_PERSON_DECIDES),
        (Answer(503, b""), cli.NOT_REACHED),
        (refusal(401, "api.key_ended"), cli.NO_KEY),
        (refusal(404, "core.route_not_found"), cli.WRONG_VERSION),
    ],
)
def test_each_exit_code(
    app: App, answer: Answer, code: int, capsys: pytest.CaptureFixture[str]
) -> None:
    app.answers["GET /core/health"] = {"version": "0.7.0"}
    app.answers["GET /projects"] = answer
    assert cli.main(["projects", "list"]) == code
    said = capsys.readouterr()
    assert said.out == "" and said.err
    assert cli.main(["projects", "list", "--json"]) == code
    assert json.loads(capsys.readouterr().err).keys() == {"code", "detail", "next_step"}
    assert f"  {code}  " in cli.EXIT_CODES


def test_without_a_key(
    store: dict[tuple[str, str], str], app: App, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["projects", "list"]) == cli.NO_KEY
    assert "nxft login" in capsys.readouterr().err
    assert app.calls == []


def test_a_file_that_is_not_there(app: App, capsys: pytest.CaptureFixture[str]) -> None:
    app.answers["GET /projects/lines/l1"] = {"id": "l1", "project_id": "p1"}
    words = ["datasets", "create", "l1", "none.jsonl", "--written-by", "people", "--licence", "own"]
    assert cli.main(words) == cli.NO
    assert capsys.readouterr().err == "No such file or directory: none.jsonl\n"


# --- the key ------------------------------------------------------------------------------------


def test_the_key_goes_into_the_secret_store_and_out_again(
    store: dict[tuple[str, str], str],
    app: App,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    types_in(monkeypatch, f"{KEY}\n")
    assert cli.main(["login"]) == cli.DONE
    assert store == {("nx-finetuning", app.address): KEY}
    assert cli.main(["status"]) == cli.DONE
    assert cli.main(["logout"]) == cli.DONE
    assert store == {}
    assert cli.main(["logout"]) == cli.DONE
    said = capsys.readouterr()
    assert KEY not in said.out + said.err


def test_a_key_that_the_app_refuses_is_not_kept(
    store: dict[tuple[str, str], str], app: App, monkeypatch: pytest.MonkeyPatch
) -> None:
    app.answers["GET /core/health"] = refusal(401, "api.key_wrong")
    types_in(monkeypatch, "nxapi-wrong\n")
    assert cli.main(["login"]) == cli.NO_KEY
    types_in(monkeypatch, "\n")
    assert cli.main(["login"]) == cli.NO_KEY
    assert store == {}


@pytest.mark.parametrize(
    "words",
    [
        ["--key", "nxapi-typed", "status"],
        ["status", "--token=nxapi-typed"],
        ["status", "--api-key", "typed-from-elsewhere"],
        ["status", "nxapi-typed"],
    ],
)
def test_a_key_on_the_command_line_is_not_used(
    words: list[str], app: App, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(words) == cli.DONE
    said = capsys.readouterr()
    assert "Warning: there is a key on the command line. It was not used." in said.err
    assert "typed" not in said.out + said.err
    assert {call.headers["authorization"] for call in app.calls} == {f"Bearer {KEY}"}


# --- versions ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(("server", "fits"), [("0.1.7", True), ("0.2.0", False), ("0.0.9", False)])
def test_status_says_which_versions_fit(
    server: str, fits: bool, app: App, capsys: pytest.CaptureFixture[str]
) -> None:
    app.answers["GET /core/health"] = {"version": server}
    assert cli.main(["status", "--json"]) == (cli.DONE if fits else cli.WRONG_VERSION)
    said = capsys.readouterr()
    assert json.loads(said.out) == {
        "address": app.address,
        "server": server,
        "tool": "0.1.0",
        "fits": fits,
    }
    assert ("install nx-finetuning" in said.err) is not fits


# --- what a person decides -----------------------------------------------------------------------------


GATE = {
    "id": "g1",
    "title": "Release Claims 3",
    "state": "open",
    "seen": "digest",
    "evidence": [{"label": "Tests", "value": "All passed"}],
    "problems": [{"reason": "No second person has looked"}],
}


@pytest.mark.parametrize(("typed", "sent"), [("y\n", True), ("n\n", False), ("", False)])
def test_a_decision_shows_the_evidence_and_asks(
    typed: str,
    sent: bool,
    app: App,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app.answers["GET /registry/gates/g1"] = GATE
    app.answers["POST /registry/gates/g1/decision"] = GATE | {"state": "approved"}
    types_in(monkeypatch, typed)
    code = cli.main(["decisions", "approve", "g1", "--reason", "It passed"])
    said = capsys.readouterr()
    assert "Tests: All passed" in said.err and "Problem: No second person" in said.err
    calls = app.called("POST /registry/gates/g1/decision")
    if sent:
        assert code == cli.DONE and "approved" in said.out
        assert calls[0].json == {"seen": "digest", "approve": True, "reason": "It passed"}
    else:
        assert code == cli.NO and calls == []


def test_a_test_that_a_version_does_not_pass(app: App, capsys: pytest.CaptureFixture[str]) -> None:
    run = {"id": "e1", "state": "succeeded", "name": "Test"}
    result = {
        "status": "not_passed",
        "summary": "2 rules are not met.",
        "rules": [{"status": "failed", "title": "Quality", "detail": "71 of 100"}],
    }
    dataset = {"version": {"dataset_name": "Claims", "number": 1, "line_id": "l1"}}
    app.answers |= {
        "GET /registry/versions/v1": {"line_id": "l1"},
        "GET /datasets/versions/d1": dataset,
        "GET /evaluation/test-sets": {"items": []},
        "POST /evaluation/test-sets/from-dataset": {"id": "t1", "name": "Rows", "blind_cases": 3},
        "POST /evaluation/lines/l1/safety-set": {"id": "t2", "name": "Safety", "blind_cases": 0},
        "POST /evaluation/runs": run,
        "GET /evaluation/runs/e1": {"run": run},
        "GET /evaluation/versions/v1/gate": {"gate": result},
    }
    assert cli.main(["test", "v1", "d1"]) == cli.NO
    assert "not_passed: 2 rules are not met." in capsys.readouterr().out
    started = [call.json["include_blind"] for call in app.called("POST /evaluation/runs")]
    assert started == [True, False]
    result["status"] = "passed"
    assert cli.main(["test", "v1", "d1"]) == cli.DONE


# --- every other call --------------------------------------------------------------------------------------


def test_any_call_of_the_reference(
    app: App, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def echo(call: Call) -> dict[str, object]:
        return {"query": call.query, "body": json.loads(call.body or b"null")}

    app.answers["GET /fit/lines"] = app.answers["POST /fit/checks"] = echo
    assert cli.main(["call", "get", "/api/v1/fit/lines", "a=1", "a=2", "b=x=y"]) == cli.DONE
    assert json.loads(capsys.readouterr().out)["query"] == {"a": ["1", "2"], "b": ["x=y"]}
    assert cli.main(["call", "POST", "/fit/checks", "--body", '{"n": 1}']) == cli.DONE
    assert json.loads(capsys.readouterr().out)["body"] == {"n": 1}
    types_in(monkeypatch, '{"n": 2}')
    assert cli.main(["call", "POST", "/fit/checks", "--body", "-"]) == cli.DONE
    assert json.loads(capsys.readouterr().out)["body"] == {"n": 2}
    assert cli.main(["call", "POST", "/fit/checks", "--body", "n=1"]) == cli.NO
    assert cli.main(["call", "GET", "/fit/lines", "no-sign"]) == cli.NO


def test_the_next_program_may_stop_reading(app: App) -> None:
    """`nxft … | head -1` ends without a word about a broken pipe."""
    rows = [{"id": str(number), "name": "Claims " * 50} for number in range(5000)]
    app.answers["GET /projects"] = {"items": rows, "next_cursor": None}
    command = [sys.executable, "-m", "nx_finetuning", "projects", "list"]
    folder = Path(cli.__file__).parents[1]
    with subprocess.Popen(
        command, cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.PIPE
    ) as process:
        assert process.stdout and process.stderr
        assert process.stdout.readline().startswith(b"PROJECT_ID")
        process.stdout.close()
        assert process.stderr.read() == b""
    assert process.returncode == 0

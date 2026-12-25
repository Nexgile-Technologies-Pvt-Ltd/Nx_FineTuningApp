"""`nxft`, the command line tool. The guide is `docs/api/command-line.md`.

Results go to the standard output, as a table or with `--json` as JSON. What happens meanwhile,
warnings and errors go to the error output, so that a result can be passed on to another program.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from . import keys
from ._http import NotReached, NxError, Refused, VersionMismatch, clean_address, same_release
from ._version import __version__
from .client import DEFAULT_ADDRESS, Client, DecisionNeeded

DONE, NO, TYPED_WRONG, A_PERSON_DECIDES, NOT_REACHED, NO_KEY, WRONG_VERSION = range(7)
STOPPED = 130

EXIT_CODES = """\
exit codes:
  0  done
  1  the app refused, the work did not end well, or a version did not pass its tests
  2  the command is not typed correctly
  3  a person has to decide first
  4  the app does not answer
  5  there is no key, or the app does not take it
  6  the server has another version, and does not know this call
"""
_KEY_OPTIONS = ("--key", "--api-key", "--token", "--password")

Row = Mapping[str, Any]
Command = Callable[["Tool", argparse.Namespace], "int | None"]


class Tool:
    """What every command needs: the client, and a way to show something."""

    def __init__(self, options: argparse.Namespace) -> None:
        address = options.address or os.environ.get("NX_API_URL") or DEFAULT_ADDRESS
        self.address, self.as_json = clean_address(address), options.json
        self._client: Client | None = None

    @property
    def nx(self) -> Client:
        if self._client is None:
            self._client = Client(self.address, say=note)
        return self._client

    def rows(self, rows: Iterable[Row], **columns: str) -> None:
        """A list. `columns` has the heading and the field, such as `NAME="name"`."""
        if self.as_json:
            show(json.dumps(list(rows), indent=2))
            return
        lines = [[_text(_field(row, field)) for field in columns.values()] for row in rows]
        if not lines:
            note("Nothing found.")
            return
        table = [list(columns), *lines]
        widths = [max(len(line[at]) for line in table) for at in range(len(columns))]
        for line in table:
            show(
                "  ".join(
                    f"{cell:{width}}" for cell, width in zip(line, widths, strict=True)
                ).rstrip()
            )

    def one(self, found: Row, **lines: str) -> None:
        """One thing. `lines` has the word before each field, such as `VERSION_ID="id"`."""
        if self.as_json:
            show(json.dumps(found, indent=2))
            return
        width = max(map(len, lines))
        for word, field in lines.items():
            show(f"{word:{width}}  {_text(_field(found, field))}")


def show(text: str) -> None:
    print(_printable(text))


def note(text: str) -> None:
    print(_printable(text), file=sys.stderr, flush=True)


def _printable(text: str) -> str:
    """The name of a document can hold signs that would move the cursor or change a terminal."""
    return "".join(sign if sign.isprintable() or sign == "\n" else " " for sign in text)


def _field(row: Row, field: str) -> Any:
    value: Any = row
    for name in field.split("."):
        value = value.get(name) if isinstance(value, Mapping) else None
    return value


def _text(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    # One row is one line, whatever stands in a name.
    return " ".join(str(value).split())


# --- the commands ----------------------------------------------------------------------------


def login(tool: Tool, options: argparse.Namespace) -> None:
    """Keep the key in the secret store of this computer"""
    if sys.stdin.isatty():
        key = getpass.getpass(f"Key for {tool.address} (it is not shown): ")
    else:
        key = sys.stdin.readline()
    key = key.strip()
    if not key:
        raise keys.KeyMissing("No key was entered.", next_step="Make one in the app, under “API”.")
    Client(tool.address, key=key).server_version()
    keys.save(tool.address, key)
    note(f"The app takes the key. It is now in the secret store, for {tool.address}.")


def logout(tool: Tool, options: argparse.Namespace) -> None:
    """Take the key out of the secret store"""
    if keys.forget(tool.address):
        note(
            "The key is gone from this computer. It still works until you take it back in the app."
        )
    else:
        note(f"The secret store has no key for {tool.address}.")


def status(tool: Tool, options: argparse.Namespace) -> int:
    """Say whether the app answers, takes the key and fits this tool"""
    server = tool.nx.server_version()
    fits = same_release(server)
    found = {"address": tool.address, "server": server, "tool": __version__, "fits": fits}
    tool.one(found, ADDRESS="address", SERVER="server", TOOL="tool", FITS="fits")
    if fits:
        return DONE
    release = ".".join(server.split(".")[:2])
    note(f"Most commands may work. To be sure, install nx-finetuning {release}.")
    return WRONG_VERSION


def projects_list(tool: Tool, options: argparse.Namespace) -> None:
    """List the projects"""
    found = tool.nx.projects.list(archived=options.archived)
    tool.rows(found, PROJECT_ID="id", NAME="name", OWNER="owner_name")


def projects_create(tool: Tool, options: argparse.Namespace) -> None:
    """Make a project"""
    made = tool.nx.projects.create(
        options.name, owner=options.owner, business_unit=options.business_unit
    )
    tool.one(made, PROJECT_ID="id", NAME="name")


def lines_list(tool: Tool, options: argparse.Namespace) -> None:
    """List the model lines of a project"""
    tool.rows(
        tool.nx.lines.list(options.project), LINE_ID="id", NAME="name", TASK="task_description"
    )


def lines_create(tool: Tool, options: argparse.Namespace) -> None:
    """Make a model line, which is one ability of a model"""
    made = tool.nx.lines.create(
        options.project, options.name, task=options.task, owner=options.owner
    )
    tool.one(made, LINE_ID="id", NAME="name")


def documents_list(tool: Tool, options: argparse.Namespace) -> None:
    """List the documents of a project"""
    found = tool.nx.documents.list(options.project)
    tool.rows(found, DOCUMENT_ID="id", STATE="state", PATH="path")


def documents_upload(tool: Tool, options: argparse.Namespace) -> None:
    """Send a folder of documents"""
    job = tool.nx.documents.upload(options.project, options.folder)
    tool.one(job, JOB_ID="id", STATE="state")


def datasets_list(tool: Tool, options: argparse.Namespace) -> None:
    """List the datasets of a project or of a model line"""
    found = tool.nx.datasets.list(project_id=options.project, line_id=options.line)
    columns = {"DATASET_ID": "id", "NAME": "dataset_name", "NUMBER": "number"}
    tool.rows(found, **columns, STATE="state", ROWS="row_count")


def datasets_create(tool: Tool, options: argparse.Namespace) -> None:
    """Make a dataset of a file, split it and freeze it"""
    made = tool.nx.datasets.from_file(
        options.line,
        options.file,
        written_by=options.written_by,
        licence=options.licence,
        model_id=options.model,
        name=options.name,
        shares=options.shares,
        freeze=not options.draft,
    )
    tool.one(made, DATASET_ID="id", NAME="dataset_name", STATE="state", ROWS="row_count")


def models(tool: Tool, options: argparse.Namespace) -> None:
    """List the models that a new version can be compared with"""
    found = tool.nx.tests.choices(options.line)["models"]
    tool.rows(found, MODEL_ID="model_id", NAME="name", COSTS_MONEY="hosted")


def train(tool: Tool, options: argparse.Namespace) -> None:
    """Train a model and wait for it"""
    if options.plan:
        choices = tool.nx.training.choices(options.line, options.dataset, model_id=options.model)
        plan = tool.nx.training.plan(choices)
        [candidate] = plan["candidates"]
        problems = [plan["blocked"]] if plan["blocked"] else candidate["problems"]
        why = "; ".join(f"{one['detail']} {one['next_step']}" for one in problems if one)
        found = {**plan, "model": candidate["model_name"], "why": why or None}
        lines = {"MODEL": "model", "CAN_START": "can_start", "WHY_NOT": "why"}
        tool.one(found, **lines, SECONDS_LOW="low_seconds", SECONDS_HIGH="high_seconds")
        return
    version = tool.nx.training.run(
        options.line,
        options.dataset,
        model_id=options.model,
        name=options.name,
        wait_for_decision=options.wait_for_decision,
    )
    tool.one(version, VERSION_ID="id", NAME="name", BASE="base_name")


def test(tool: Tool, options: argparse.Namespace) -> int:
    """Test a version and say whether it may be released"""
    report = tool.nx.tests.run(
        options.version, options.dataset, compare_with=options.compare_with, hide=options.hide
    )
    result = report["gate"]
    if tool.as_json:
        show(json.dumps(report, indent=2))
    else:
        tool.rows(result["rules"], RESULT="status", RULE="title", DETAIL="detail")
        show(f"{result['status']}: {result['summary']}")
    return DONE if result["status"] == "passed" else NO


def check(tool: Tool, options: argparse.Namespace) -> int:
    """Run every test that a release needs, and say whether the version passed"""
    found = tool.nx.tests.check(
        options.version, asked_by=options.asked_by, wait=not options.start_only
    )
    if tool.as_json:
        show(json.dumps(found, indent=2))
    else:
        if found["finished"]:
            tool.rows(found["gate"]["rules"], RESULT="status", RULE="title", DETAIL="detail")
        show(f"{found['state']}: {found['summary']}")
        if found["next_step"]:
            show(found["next_step"])
    return DONE if options.start_only or found["passed"] else NO


def versions_list(tool: Tool, options: argparse.Namespace) -> None:
    """List the versions of a project or of a model line"""
    found = tool.nx.versions.list(project_id=options.project, line_id=options.line)
    tool.rows(found, VERSION_ID="id", NAME="name", STATUS="status", BASE="base_name")


def versions_release(tool: Tool, options: argparse.Namespace) -> None:
    """Ask a person whether this version may answer real users"""
    gate = tool.nx.versions.ask_for_release(options.version)
    _show_question(tool, gate)


def versions_export(tool: Tool, options: argparse.Namespace) -> None:
    """Save a version as one ZIP file"""
    made = tool.nx.versions.export(options.version, options.file)
    note(f"Saved {options.file} with {len(made['files'])} files inside.")
    for missing in made["left_out"]:
        note(f"Left out: {missing}")
    tool.one(made, EXPORT_ID="id", SIZE_BYTES="size_bytes")


def decisions_list(tool: Tool, options: argparse.Namespace) -> None:
    """List what waits for a person"""
    found = tool.nx.decisions.list(options.project)
    tool.rows(found, GATE_ID="id", KIND="kind", PROBLEMS="problem_count", QUESTION="title")


def decisions_show(tool: Tool, options: argparse.Namespace) -> None:
    """Show a question with its evidence"""
    _show_question(tool, tool.nx.decisions.get(options.gate))


def decisions_approve(tool: Tool, options: argparse.Namespace) -> int:
    """Say yes, after you have read the evidence"""
    return _decide(tool, options, approve=True)


def decisions_refuse(tool: Tool, options: argparse.Namespace) -> int:
    """Say no"""
    return _decide(tool, options, approve=False)


def _decide(tool: Tool, options: argparse.Namespace, *, approve: bool) -> int:
    """A person decides, so there is no option that leaves out the question."""
    gate = tool.nx.decisions.get(options.gate)
    note(_question_text(gate))
    word = "Approve" if approve else "Refuse"
    print(f"{word} this? [y/N] ", end="", file=sys.stderr, flush=True)
    if sys.stdin.readline().strip().lower() != "y":
        note("Nothing was decided.")
        return NO
    decided = tool.nx.decisions.decide(gate, approve=approve, reason=options.reason)
    tool.one(decided, GATE_ID="id", STATE="state")
    return DONE


def _show_question(tool: Tool, gate: Any) -> None:
    if tool.as_json:
        show(json.dumps(gate, indent=2))
    else:
        show(f"GATE_ID  {gate['id']}\n{_question_text(gate)}")


def _question_text(gate: Any) -> str:
    lines = [f"{_text(gate['title'])} ({gate['state']})"]
    lines += [f"  {_text(item['label'])}: {_text(item['value'])}" for item in gate["evidence"]]
    lines += [f"  Problem: {_text(problem['reason'])}" for problem in gate["problems"]]
    return "\n".join(lines)


def jobs_list(tool: Tool, options: argparse.Namespace) -> None:
    """List slow work"""
    found = tool.nx.jobs.list(project_id=options.project, state=options.state)
    tool.rows(found, JOB_ID="id", STATE="state", TITLE="title")


def jobs_wait(tool: Tool, options: argparse.Namespace) -> None:
    """Wait for the end of a job"""
    tool.one(tool.nx.jobs.wait(options.job), JOB_ID="id", STATE="state", TITLE="title")


def jobs_cancel(tool: Tool, options: argparse.Namespace) -> None:
    """Stop a job for good"""
    tool.one(tool.nx.jobs.cancel(options.job), JOB_ID="id", STATE="state", TITLE="title")


def mcp(tool: Tool, options: argparse.Namespace) -> None:
    """Offer the main steps as tools to a coding agent, over the Model Context Protocol"""
    from .agent import Toolbox
    from .mcp_server import server

    # The other program reads the standard output, so nothing else may be written there.
    server(Toolbox(tool.nx, options.files)).run()


def call(tool: Tool, options: argparse.Namespace) -> None:
    """Send any call of the reference, and print the answer as JSON"""
    body = None
    if options.body is not None:
        text = sys.stdin.read() if options.body == "-" else options.body
        try:
            body = json.loads(text)
        except ValueError as error:
            raise NxError(
                f"The body is not JSON: {error}", next_step='For example: --body \'{"name": "x"}\''
            ) from None
    query: dict[str, Any] = {}
    for pair in options.query:
        name, sign, value = pair.partition("=")
        if not sign:
            raise NxError(f"“{pair}” has no sign =.", next_step="For example: limit=10")
        query.setdefault(name, []).append(value)
    path = options.path.removeprefix("/api/v1")
    answer = tool.nx.call(options.method.upper(), path, body, **query)
    if isinstance(answer, bytes):
        sys.stdout.flush()
        sys.stdout.buffer.write(answer)
    elif answer is not None:
        show(json.dumps(answer, indent=2))


# --- the words -------------------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    """Adds the exit codes and the options for all to the help of each command."""

    def __init__(self, *args: Any, **more: Any) -> None:
        more.setdefault("formatter_class", argparse.RawDescriptionHelpFormatter)
        more.setdefault("epilog", EXIT_CODES)
        more["allow_abbrev"] = False  # a new option would change what a shorter word means
        super().__init__(*args, **more)


def parser() -> argparse.ArgumentParser:
    top = _Parser(
        prog="nxft",
        description="Trains, tests and releases models with Nx FineTuningApp.\n\n"
        f"The key comes from the variable {keys.KEY} or from the secret store (nxft login).",
    )
    top.add_argument("--version", action="version", version=f"nxft {__version__}")
    _for_all(top, is_top=True)
    groups = top.add_subparsers(title="commands", metavar="COMMAND", required=True)

    def command(where: Any, name: str, work: Command) -> argparse.ArgumentParser:
        about = work.__doc__ or ""
        made: argparse.ArgumentParser = where.add_parser(name, help=about, description=f"{about}.")
        _for_all(made)
        made.set_defaults(work=work)
        return made

    def group(name: str, about: str) -> Any:
        made = groups.add_parser(name, help=about, description=f"{about}.")
        _for_all(made)
        return made.add_subparsers(title="commands", metavar="COMMAND", required=True)

    command(groups, "login", login)
    command(groups, "logout", logout)
    command(groups, "status", status)

    place = group("projects", "Projects")
    command(place, "list", projects_list).add_argument(
        "--archived", action="store_true", help="also archived ones"
    )
    one = command(place, "create", projects_create)
    one.add_argument("name", metavar="NAME")
    one.add_argument("--owner", required=True, help="the name of the person who answers for it")
    one.add_argument("--business-unit", default="Not given", metavar="UNIT")

    place = group("lines", "Model lines, each one ability of a model")
    command(place, "list", lines_list).add_argument("project", metavar="PROJECT_ID")
    one = command(place, "create", lines_create)
    one.add_argument("project", metavar="PROJECT_ID")
    one.add_argument("name", metavar="NAME")
    one.add_argument("--task", required=True, help="one sentence that says what the model does")
    one.add_argument("--owner", required=True, help="the name of the person who answers for it")

    place = group("documents", "Documents")
    command(place, "list", documents_list).add_argument("project", metavar="PROJECT_ID")
    one = command(place, "upload", documents_upload)
    one.add_argument("project", metavar="PROJECT_ID")
    one.add_argument("folder", metavar="FOLDER", help="a folder with all that is in it, or a file")

    place = group("datasets", "Datasets")
    _where(command(place, "list", datasets_list))
    one = command(place, "create", datasets_create)
    one.add_argument("line", metavar="LINE_ID")
    one.add_argument("file", metavar="FILE", help="for example JSON lines, one row in each line")
    one.add_argument("--written-by", required=True, choices=("people", "model", "in_file"))
    one.add_argument("--licence", required=True, help="what allows you to use the data")
    one.add_argument("--model", metavar="MODEL_ID", help="the model that wrote the answers")
    one.add_argument("--name", help="without this, the name of the file")
    one.add_argument(
        "--shares",
        type=_shares,
        metavar="65,10,25",
        help="percent of the rows for training, for validation and for tests",
    )
    one.add_argument("--draft", action="store_true", help="do not freeze it")

    command(groups, "models", models).add_argument("line", metavar="LINE_ID")
    one = command(groups, "train", train)
    one.add_argument("line", metavar="LINE_ID")
    one.add_argument("dataset", metavar="DATASET_ID")
    one.add_argument("--model", metavar="MODEL_ID", help="without this, what the app suggests")
    one.add_argument("--name", help="the name of the run")
    one.add_argument("--plan", action="store_true", help="only say what would happen")
    one.add_argument(
        "--wait-for-decision",
        action="store_true",
        help="wait when a person has to decide first. Without this, the command ends with 3",
    )
    one = command(groups, "test", test)
    one.add_argument("version", metavar="VERSION_ID")
    one.add_argument("dataset", metavar="DATASET_ID")
    one.add_argument(
        "--compare-with", metavar="MODEL_ID", help="the model to keep up with, see: nxft models"
    )
    one.add_argument(
        "--hide", type=float, default=0.5, metavar="SHARE", help="cases that nobody sees (0.5)"
    )

    one = command(groups, "check", check)
    one.add_argument("version", metavar="VERSION_ID")
    one.add_argument(
        "--asked-by", default="", metavar="TEXT", help="the activity log shows it with the tests"
    )
    one.add_argument(
        "--start-only",
        action="store_true",
        help="do not wait. The same command without this brings the result later",
    )

    place = group("versions", "Versions of a model")
    _where(command(place, "list", versions_list))
    command(place, "release", versions_release).add_argument("version", metavar="VERSION_ID")
    one = command(place, "export", versions_export)
    one.add_argument("version", metavar="VERSION_ID")
    one.add_argument("file", metavar="FILE", help="the ZIP file to write")

    place = group("decisions", "Decisions by a person")
    command(place, "list", decisions_list).add_argument("project", metavar="PROJECT_ID")
    command(place, "show", decisions_show).add_argument("gate", metavar="GATE_ID")
    for name, work in (("approve", decisions_approve), ("refuse", decisions_refuse)):
        one = command(place, name, work)
        one.add_argument("gate", metavar="GATE_ID")
        one.add_argument("--reason", required=True, help="it is stored with the decision")

    place = group("jobs", "Slow work")
    one = command(place, "list", jobs_list)
    one.add_argument("--project", metavar="PROJECT_ID")
    one.add_argument("--state", help="one of the states, or active, or ended")
    command(place, "wait", jobs_wait).add_argument("job", metavar="JOB_ID")
    command(place, "cancel", jobs_cancel).add_argument("job", metavar="JOB_ID")

    one = command(groups, "mcp", mcp)
    one.add_argument(
        "--files",
        default=".",
        metavar="FOLDER",
        help="the only folder from which the agent can send files. Without this, the one you are in",
    )

    one = command(groups, "call", call)
    one.add_argument("method", metavar="METHOD", help="get, post, put, patch or delete")
    one.add_argument("path", metavar="PATH", help="for example /projects")
    one.add_argument("query", metavar="NAME=VALUE", nargs="*", help="what stands after the ?")
    one.add_argument("--body", metavar="JSON", help="the body, or - to read it from the input")
    return top


def _shares(text: str) -> dict[str, float]:
    try:
        train, validation, test_part = (float(part) for part in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError("enter three numbers, for example 65,10,25") from None
    return {"train": train, "validation": validation, "test": test_part}


def _for_all(made: argparse.ArgumentParser, *, is_top: bool = False) -> None:
    """These may stand before or after the command."""
    missing: Any = None if is_top else argparse.SUPPRESS
    made.add_argument(
        "--address",
        metavar="URL",
        default=missing,
        help=f"or the variable NX_API_URL ({DEFAULT_ADDRESS})",
    )
    made.add_argument(
        "--json", action="store_true", default=False if is_top else missing, help="print JSON"
    )


def _where(made: argparse.ArgumentParser) -> None:
    made.add_argument("--project", metavar="PROJECT_ID")
    made.add_argument("--line", metavar="LINE_ID")


def without_keys(words: Sequence[str]) -> list[str]:
    """Take a key out of the command, and say why it was not used."""
    kept: list[str] = []
    found = False
    skip = False
    for word in words:
        if skip:
            skip = False
        elif word in _KEY_OPTIONS:
            found = skip = True
        elif word.startswith(tuple(f"{option}=" for option in _KEY_OPTIONS)) or word.startswith(
            keys.KEYS_START_WITH
        ):
            found = True
        else:
            kept.append(word)
    if found:
        note(
            "Warning: there is a key on the command line. It was not used. The history of your shell "
            "keeps it, and other programs can read it. Take it back in the app, under “API”, and "
            f"make a new one. Then run “nxft login”, or set the variable {keys.KEY}."
        )
    return kept


def main(words: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # a console may not know every letter
    options = parser().parse_args(without_keys(sys.argv[1:] if words is None else words))
    try:
        code = options.work(Tool(options), options) or DONE
        sys.stdout.flush()
        return int(code)
    except NxError as error:
        _say_error(error, as_json=options.json)
        return _code_of(error)
    except BrokenPipeError:  # the program behind the | has read enough
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return DONE
    except KeyboardInterrupt:
        note("Stopped. What the app has started goes on.")
        return STOPPED
    except OSError as error:  # a file that is not there, or that nobody may read
        note(f"{error.strerror or error}: {error.filename}" if error.filename else str(error))
        return NO


def _say_error(error: NxError, *, as_json: bool) -> None:
    if as_json:
        code = error.code if isinstance(error, Refused) else None
        found = {"code": code, "detail": error.detail, "next_step": error.next_step}
        note(json.dumps(found, indent=2))
    else:
        note(str(error))


def _code_of(error: NxError) -> int:
    if isinstance(error, VersionMismatch):
        return WRONG_VERSION
    if isinstance(error, DecisionNeeded):
        return A_PERSON_DECIDES
    if isinstance(error, NotReached):
        return NOT_REACHED
    if isinstance(error, keys.KeyMissing) or (isinstance(error, Refused) and error.status == 401):
        return NO_KEY
    return NO

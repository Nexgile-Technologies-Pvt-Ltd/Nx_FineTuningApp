"""Simulated tools for tool-using agents (#131, TRN-14). Every tool, call and answer is made up."""

from __future__ import annotations

import json
from typing import Any

import pytest

from nx_engine.contracts.datasets import Message, NewRow, RowKind, RowOrigin, Split, ToolCall
from nx_engine.contracts.training import (
    SECRET_MARK,
    DatasetRef,
    Method,
    RunFolder,
    SimulatedTool,
    Stage,
    ToolAnswer,
    ToolSet,
    ToolsRef,
    TrainingError,
    hide_secrets,
    read_tool_set,
)
from nx_engine.fakes.datasets import CHAT_VERSION_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.fakes.training import sample_spec

from ..prepare import prepare_run_folder
from ..service import service
from ..tools import Replay, combine, replay
from .conftest import Lab

KEY = "sk-" + "a1b2c3d4" * 4
"""A made-up key, in the shape of one."""

DESCRIBED = [
    {
        "type": "function",
        "function": {
            "name": "find_policy",
            "description": "Finds a made-up policy.",
            "parameters": {
                "type": "object",
                "properties": {
                    "policy_id": {"type": "string", "pattern": "^P-[0-9]+$"},
                    "api_key": {"type": "string"},
                },
                "required": ["policy_id"],
                "additionalProperties": False,
            },
        },
    }
]


def talk(policy: str, holder: str, *, key: str | None = None) -> tuple[Message, ...]:
    values: dict[str, Any] = {"policy_id": policy}
    if key is not None:
        values["api_key"] = key
    return (
        Message(role="user", content=f"Who holds policy {policy}?"),
        Message(
            role="assistant",
            content="",
            tool_calls=(
                ToolCall(id=f"c-{policy}", name="find_policy", arguments=json.dumps(values)),
            ),
        ),
        Message(
            role="tool",
            name="find_policy",
            tool_call_id=f"c-{policy}",
            content=json.dumps({"holder": holder, "note": f"token {KEY}"}),
        ),
        Message(role="assistant", content=f"{holder} holds policy {policy}."),
    )


def tool_rows() -> list[NewRow]:
    rows = [
        NewRow(
            kind=RowKind.CHAT,
            messages=talk("P-1", "Ana", key="very private"),
            origin=RowOrigin.PERSON,
            tools=json.dumps(DESCRIBED),
        ),
        NewRow(kind=RowKind.CHAT, messages=talk("P-2", "Ben"), origin=RowOrigin.PERSON),
        # Only in the validation part: given in the test, never in training.
        NewRow(
            kind=RowKind.CHAT,
            messages=talk("P-9", "Ivy"),
            origin=RowOrigin.PERSON,
            split=Split.VALIDATION,
        ),
        # In both parts: training sees it, so it is no test of something unseen.
        NewRow(
            kind=RowKind.CHAT,
            messages=talk("P-2", "Ben"),
            origin=RowOrigin.PERSON,
            split=Split.VALIDATION,
        ),
        # Values that are no JSON object cannot be looked up.
        NewRow(
            kind=RowKind.CHAT,
            messages=(
                Message(role="user", content="Count."),
                Message(
                    role="assistant",
                    content="",
                    tool_calls=(ToolCall(id="c-x", name="count_claims", arguments="not json"),),
                ),
                Message(role="tool", name="count_claims", tool_call_id="c-x", content="3"),
                Message(role="assistant", content="3."),
            ),
            origin=RowOrigin.PERSON,
        ),
    ]
    return rows


def a_version(lab: Lab) -> str:
    draft = lab.datasets.create_draft(
        project_id=CLAIMS_PROJECT_ID, name="Sample: recorded calls", line_id=CLAIMS_LINE_ID
    )
    lab.datasets.add_rows(draft.id, tool_rows())
    return lab.datasets.freeze(draft.id).id


# The format


def test_a_tool_set_has_one_spelling_and_one_digest() -> None:
    tools = ToolSet(
        tools=(
            SimulatedTool(
                name="ping", description="Says pong.", answers=(ToolAnswer(result="pong"),)
            ),
        )
    )
    again = read_tool_set(json.dumps(json.loads(tools.text()), indent=4))
    assert again == tools and again.digest == tools.digest
    assert tools.digest.startswith("sha256:")


@pytest.mark.parametrize(
    ("tools", "said"),
    [
        ([{"name": "a b", "description": "x"}], "must start with a letter"),
        ([{"name": "a", "description": "x"}, {"name": "a", "description": "y"}], "own name: a"),
        (
            [{"name": "a", "description": "x", "answers": [{"when": {"b": 1}, "result": 1}]}],
            "values that the tool does not take: b",
        ),
        (
            [
                {
                    "name": "a",
                    "description": "x",
                    "parameters": {"type": "object", "properties": {"b": {"format": "date"}}},
                }
            ],
            "uses format, which the simulator does not check",
        ),
        ([{"name": "a", "description": f"Use {KEY}."}], "looks like a password or a key"),
        ([{"name": "a", "description": "x", "url": "https://example.com"}], "url"),
        (
            [{"name": "a", "description": "x", "answers": [{"result": 1, "error": "no"}]}],
            "not both",
        ),
    ],
)
def test_a_tool_set_that_cannot_be_simulated_is_refused(tools: list[Any], said: str) -> None:
    with pytest.raises(ValueError, match=said):
        read_tool_set(json.dumps({"schema": "nx.tools/v1", "tools": tools}))


def test_secrets_of_recorded_calls_are_replaced_and_counted() -> None:
    cleaned, count = hide_secrets(
        {
            "password": "hunter2",
            "query": f"key {KEY} here",
            "rows": [{"Authorization": "x"}],
            "n": 3,
        }
    )
    assert cleaned == {
        "password": SECRET_MARK,
        "query": f"key {SECRET_MARK} here",
        "rows": [{"Authorization": SECRET_MARK}],
        "n": 3,
    }
    assert count == 3


# The replay of recorded calls


def test_recorded_calls_become_answers_and_those_of_the_validation_part_wait_for_the_test(
    lab: Lab,
) -> None:
    found = replay(lab.datasets.iter_rows(a_version(lab)))
    answers = found.answers["find_policy"]
    by_policy = {json.loads(key)["policy_id"]: one for key, one in answers.items()}
    assert by_policy["P-9"].test_only and not by_policy["P-2"].test_only
    assert not by_policy["P-1"].made_up
    assert found.unreadable == 1
    # The key in the values, and the key in each of the four answers of the tool.
    assert found.hidden_secrets == 5
    assert by_policy["P-1"].when == {"policy_id": "P-1", "api_key": SECRET_MARK}
    assert KEY not in json.dumps([one.model_dump() for one in answers.values()])


def test_the_recorded_description_is_kept_as_far_as_the_simulator_checks_it() -> None:
    found = Replay(tools={"find_policy": DESCRIBED[0]["function"]})  # type: ignore[dict-item]
    tool_set, notes = combine(found, None)
    [tool] = tool_set.tools
    assert tool.parameters == {
        "type": "object",
        "properties": {"policy_id": {"type": "string"}, "api_key": {"type": "string"}},
        "required": ["policy_id"],
    }
    assert notes == []


def test_a_person_describes_a_tool_better_and_adds_made_up_answers() -> None:
    found = Replay(
        answers={
            "count_claims": {
                "a": ToolAnswer(when={"policy_id": "P-1"}, result={"claims": 2}, made_up=False),
                "b": ToolAnswer(when={"policy": "P-1"}, result={"claims": 2}, made_up=False),
            }
        }
    )
    written = ToolSet(
        tools=(
            SimulatedTool(
                name="count_claims",
                description="Counts the claims of a made-up policy.",
                parameters={"type": "object", "properties": {"policy_id": {"type": "string"}}},
                answers=(ToolAnswer(when={"policy_id": "P-1"}, result={"claims": 5}),),
                otherwise=ToolAnswer(result={"claims": 0}),
            ),
        )
    )
    tool_set, notes = combine(found, written)
    [tool] = tool_set.tools
    assert tool.description == "Counts the claims of a made-up policy."
    # The person's answer comes first, so the simulator gives it.
    assert [one.result for one in tool.answers] == [{"claims": 5}, {"claims": 2}]
    assert notes == [
        "1 recorded calls of count_claims have values that your description does not have, and "
        "were left out."
    ]


def test_a_tool_without_a_recorded_description_gets_a_note() -> None:
    found = Replay(
        answers={"ping": {"x": ToolAnswer(when={"host": "a"}, result="pong", made_up=False)}}
    )
    tool_set, notes = combine(found, None)
    assert tool_set.tools[0].parameters == {
        "type": "object",
        "properties": {"host": {"type": "string"}},
    }
    assert notes == ["ping has no recorded description. Write one, so the model knows it."]


def test_without_any_tool_nothing_is_made() -> None:
    with pytest.raises(TrainingError) as refused:
        combine(Replay(), None)
    assert refused.value.code == "training.no_tools"


# The routes


def test_tools_are_made_from_recorded_calls_kept_and_logged(lab: Lab) -> None:
    version = a_version(lab)
    made = lab.post(
        "/tool-sets",
        {
            "project_id": CLAIMS_PROJECT_ID,
            "line_id": CLAIMS_LINE_ID,
            "name": "Sample: claims tools",
            "dataset_version_id": version,
        },
    )
    # The call of `count_claims` could not be read, so nothing is known of that tool.
    assert [one["name"] for one in made["tools"]] == ["find_policy"]
    assert (made["answers"], made["test_only"], made["made_up"], made["hidden_secrets"]) == (
        3,
        1,
        0,
        5,
    )
    assert made["notes"][0].startswith("5 keys or passwords in recorded calls were replaced")
    assert made["tools_ref"] == {
        "tool_set_id": made["id"],
        "digest": made["digest"],
        "max_turns": 6,
    }
    assert lab.get("/tool-sets", line_id=CLAIMS_LINE_ID)["items"][0]["id"] == made["id"]
    text = lab.get(f"/tool-sets/{made['id']}/file")["text"]
    assert KEY not in text and "very private" not in text and SECRET_MARK in text
    assert "training.tool_set_made" in lab.security.audit.actions()


def test_a_file_that_a_person_wrote_becomes_tools(lab: Lab) -> None:
    written = {
        "schema": "nx.tools/v1",
        "tools": [{"name": "ping", "description": "Says pong.", "otherwise": {"result": "pong"}}],
    }
    made = lab.post(
        "/tool-sets",
        {
            "project_id": CLAIMS_PROJECT_ID,
            "line_id": CLAIMS_LINE_ID,
            "name": "Sample: ping",
            "file": json.dumps(written),
        },
    )
    assert made["tools"][0]["otherwise"] and made["made_up"] == 1
    refused = lab.post(
        "/tool-sets",
        {
            "project_id": CLAIMS_PROJECT_ID,
            "line_id": CLAIMS_LINE_ID,
            "name": "Sample: broken",
            "file": "{}",
        },
        status=422,
    )
    assert refused["code"] == "training.tools_not_valid"


def test_a_run_names_tools_of_its_own_line_as_they_were_kept(lab: Lab) -> None:
    info = service().tools.make(
        project_id=CLAIMS_PROJECT_ID,
        line_id=CLAIMS_LINE_ID,
        name="Sample",
        written=json.dumps(
            {"tools": [{"name": "ping", "description": "Says pong.", "otherwise": {"result": 1}}]}
        ),
    )
    tools = service().tools
    assert tools.require(info.ref(3), project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    other = ToolsRef(tool_set_id=info.id, digest="0" * 64)
    with pytest.raises(TrainingError) as changed:
        tools.require(other, project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    assert changed.value.code == "training.tools_changed"
    with pytest.raises(TrainingError) as elsewhere:
        tools.require(info.ref(3), project_id=CLAIMS_PROJECT_ID, line_id="another line")
    assert elsewhere.value.code == "training.tools_not_found"


def test_the_run_folder_gets_the_tools_of_an_agent(lab: Lab, tmp_path: Any) -> None:
    tools = ToolSet(tools=(SimulatedTool(name="ping", description="Says pong."),))
    version = lab.datasets.get_version(CHAT_VERSION_ID)
    assert version.digest is not None
    stage = Stage(
        method=Method.GRPO,
        dataset=DatasetRef(version_id=version.id, digest=version.digest),
        tools=ToolsRef(tool_set_id="t", digest=tools.digest),
    )
    spec = sample_spec().model_copy(update={"stages": (stage,)})
    folder = RunFolder(tmp_path / "run")
    inputs = prepare_run_folder(
        folder, spec, lab.datasets, code_version="test", tools=lambda ref: tools
    )
    written = inputs.stages[0].tools
    assert written is not None and written.tools == 1
    assert ToolSet.model_validate_json(folder.resolve(written.path).read_text()) == tools
    assert written.path.startswith("data/"), "locked with the rows at the end of the run"

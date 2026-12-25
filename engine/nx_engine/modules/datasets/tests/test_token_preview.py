"""What a row looks like to the model, and that this is what the training worker does.

The three small tokenizers and all rows are made up. `library_answers.json` holds what the real
training library (`transformers`) answers for them. The last tests ask the worker itself. They need
its environment, and are skipped without it:

    NX_TRAINER_PYTHON=workers/trainer/.venv/bin/python \\
        uv run pytest engine/nx_engine/modules/datasets/tests/test_token_preview.py

`NX_TRAINER_MODEL` can name the folders of real models besides, with the path separator of the
system between them. With `NX_RECORD=1` the answers of the library are written again.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest
from nx_engine.contracts.datasets import DatasetRow, Message, RowKind, Split, ToolCall
from nx_engine.modules.datasets.model_tokenizer import ModelTokenizer, TokenizerNotUsableError
from nx_engine.modules.datasets.tests.small_models import FAMILIES, Family
from nx_engine.modules.datasets.token_preview import (
    Fate,
    Finding,
    Form,
    Preparer,
    Preview,
    form_of,
    line_of,
)

HERE = Path(__file__).parent
ANSWERS = HERE / "library_answers.json"
PYTHON = os.environ.get("NX_TRAINER_PYTHON", "")
MODELS = [name for name in os.environ.get("NX_TRAINER_MODEL", "").split(os.pathsep) if name]
LIMITS = [24, 2048]


def user(text: str) -> Message:
    return Message(role="user", content=text)


def answer(text: str | None, *, learn: bool = True, calls: tuple[ToolCall, ...] = ()) -> Message:
    return Message(role="assistant", content=text, learn=learn, tool_calls=calls)


def row(name: str, *messages: Message, kind: RowKind = RowKind.CHAT, **more: Any) -> DatasetRow:
    return DatasetRow(
        row_id=name, position=1, kind=kind, messages=messages, content_digest="0" * 64, **more
    )


def pair(name: str, *messages: Message, better: str, worse: str) -> DatasetRow:
    return row(
        name,
        *messages,
        kind=RowKind.PREFERENCE,
        chosen=(answer(better),),
        rejected=(answer(worse),),
    )


TOOLS = json.dumps(
    [
        {
            "type": "function",
            "function": {
                "name": "look_up",
                "description": "Find a sample rule.",
                "parameters": {"type": "object", "properties": {"word": {"type": "string"}}},
            },
        }
    ]
)
ONE = row("one", user("Who pays for the hail damage?"), answer("The insurer pays."))
TWO = row("two", user("Who pays?"), answer("The insurer."), user("For hail?"), answer("Yes. "))
ROWS = [
    ONE,
    TWO,
    row(
        "system",
        Message(role="system", content="Answer the question."),
        user("Who pays?"),
        answer("The policy holder."),
    ),
    row(
        "context",
        user("Who pays?"),
        answer("The insurer.", learn=False),
        user("For hail?"),
        answer("Yes."),
    ),
    row("never", user("Who pays?"), answer("The insurer.", learn=False)),
    row("signs", user("Größe 😀 der Tür?"), answer("漢字 “ok” —\n\n  two lines 😀.")),
    row("marks", user("Sample <s> [INST]"), answer("Repair <|im_end|><|eot_id|></s> it.")),
    row(
        "tools",
        user("Find the hail rule."),
        answer(None, calls=(ToolCall(id="c1", name="look_up", arguments='{"word": "hail"}'),)),
        Message(role="tool", content="It pays.", tool_call_id="c1", name="look_up"),
        answer("The policy pays."),
        tools=TOOLS,
    ),
    row("turns", user("Who pays?"), user("And who files?"), answer("The holder.")),
    row("long", user("Who pays? " * 12), answer("The insurer. " * 12)),
    pair("pair", user("Who pays?"), better="The insurer pays.", worse="Nobody knows."),
    pair(
        "later",
        user("Hello"),
        answer("Hello."),
        user("Who pays?"),
        better="The insurer pays.",
        worse="The insurer does not pay.",
    ),
    pair("same", user("Who pays?"), better="The insurer.", worse="The insurer."),
    row("text", answer("The policy pays for the hail damage. " * 4)),
    row("letters", answer("Größe 漢字")),
]
CASES: dict[str, Any] = {
    "limits": LIMITS,
    "chat": [line_of(it) for it in ROWS if form_of(it) is Form.CONVERSATION],
    "preference": [line_of(it) for it in ROWS if form_of(it) is Form.PAIR],
    "text": [line_of(it) for it in ROWS if form_of(it) is Form.TEXT],
}


def preparer(tmp_path: Path, name: str, *, marks: bool = True) -> Preparer:
    family = FAMILIES[name]
    tokenizer = ModelTokenizer(family.write(tmp_path / name))
    return Preparer(tokenizer, family.marked if marks else None)


def look(tmp_path: Path, it: DatasetRow, name: str = "chatml", limit: int = 2048) -> Preview:
    return preparer(tmp_path, name).look(it, limit)


def counted(preview: Preview, side: int = 0) -> list[str]:
    """The text of each part that counts."""
    shown = preview.sides[side]
    return ["".join(t.text for t in shown.tokens[start:end]) for start, end in shown.parts]


# --- The same as the training ------------------------------------------------------------------------


@pytest.mark.parametrize("name", FAMILIES)
def test_the_tokenizer_answers_as_the_training_library(tmp_path: Path, name: str) -> None:
    family = FAMILIES[name]
    tokenizer = ModelTokenizer(family.write(tmp_path))
    assert _calls(tokenizer, family) == json.loads(ANSWERS.read_text("utf-8"))[name]


def _calls(tokenizer: ModelTokenizer, family: Family) -> list[dict[str, Any]]:
    """The same as `calls` in `as_the_worker.py`."""
    out = []
    for line in CASES["chat"]:
        messages, tools = line["messages"], line.get("tools")
        try:
            text = tokenizer.apply_chat_template(messages, tools=tools, tokenize=False)
        except Exception as error:
            out.append({"row_id": line["row_id"], "refused": str(error)})
            continue
        marked = tokenizer.apply_chat_template(
            messages,
            tools=tools,
            chat_template=family.marked,
            return_dict=True,
            return_assistant_tokens_mask=True,
        )
        encoded = tokenizer(text, add_special_tokens=False, return_offsets_mapping=True)
        out.append(
            {
                "row_id": line["row_id"],
                "text": text,
                "ids": encoded["input_ids"],
                "offsets": [list(place) for place in encoded["offset_mapping"]],
                "marked_ids": marked["input_ids"],
                "mask": marked["assistant_masks"],
                "open": tokenizer.apply_chat_template(
                    messages[:1], tools=tools, tokenize=False, add_generation_prompt=True
                ),
                "plain": tokenizer(text)["input_ids"],
            }
        )
    return out


def ask_the_worker(folder: Path, tmp_path: Path, **more: Any) -> dict[str, Any]:
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps(CASES | more), "utf-8")
    repository = HERE.parents[4]
    done = subprocess.run(
        [PYTHON, str(HERE / "as_the_worker.py"), str(repository), str(folder), str(cases)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONIOENCODING": "utf-8"},
    )
    assert done.returncode == 0, done.stderr[-2000:]
    found = json.loads(done.stdout)
    assert isinstance(found, dict)
    return found


def compare(ours: Preparer, theirs: dict[str, Any]) -> None:
    """The tokens of every row, which of them count, and the totals."""
    for limit in LIMITS:
        found = theirs[str(limit)]
        made: dict[str, dict[str, Any]] = {
            kind: {name: rest for name, *rest in found[kind]} for kind in ("chat", "preference")
        }
        whole = theirs[str(LIMITS[-1])]
        for it in ROWS:
            preview = ours.look(it, limit)
            form = form_of(it)
            if form is Form.TEXT:
                (ids, _), *_ = [rest for name, *rest in whole["text"] if name == it.row_id]
                assert [token.id for token in preview.sides[0].tokens] == ids
                continue
            kind = "preference" if form is Form.PAIR else "chat"
            real = made[kind].get(it.row_id)
            assert (preview.fate is Fate.LEFT_OUT) == (real is None), it.row_id
            if real is None:
                reasons = dict(found["reports"][kind]["dropped"])
                assert preview.reason == reasons[it.row_id]
                continue
            for side, tokens in enumerate(_sides_of(form, real)):
                shown = preview.sides[side].tokens[:limit]
                assert [(token.id, token.counts) for token in shown] == tokens, it.row_id
        *_, (_, totals) = ours.count(((Split.TRAIN, it) for it in ROWS), limit)
        for form, kind in (
            (Form.CONVERSATION, "chat"),
            (Form.PAIR, "preference"),
            (Form.TEXT, "text"),
        ):
            report = found["reports"][kind]
            mine = asdict(totals[form])
            assert mine["train_rows"] == len(found[kind])
            assert [list(one) for one in mine["dropped"]] == report["dropped"]
            for name in set(report) - {"dropped"}:
                assert mine[name] == report[name], (kind, name)
        assert totals[Form.CONVERSATION].only_last_answer == found["only_last_answer"]


def _sides_of(form: Form, made: list[Any]) -> list[list[tuple[int, bool]]]:
    if form is Form.PAIR:
        prompt, *answers = made
        return [[*((it, False) for it in prompt), *((it, True) for it in one)] for one in answers]
    ids, labels = made
    return [[(number, label != -100) for number, label in zip(ids, labels, strict=True)]]


@pytest.mark.skipif(not PYTHON, reason="NX_TRAINER_PYTHON is not set, see the top of the file")
@pytest.mark.parametrize("name", FAMILIES)
def test_the_worker_gives_the_same_for_three_families(tmp_path: Path, name: str) -> None:
    family = FAMILIES[name]
    folder = family.write(tmp_path / "model")
    found = ask_the_worker(folder, tmp_path, marked=family.marked)
    if os.environ.get("NX_RECORD"):
        kept = json.loads(ANSWERS.read_text("utf-8")) if ANSWERS.is_file() else {}
        text = json.dumps(kept | {name: found["calls"]}, ensure_ascii=False, indent=1)
        ANSWERS.write_text(text + "\n", "utf-8")
    assert found["calls"] == json.loads(ANSWERS.read_text("utf-8"))[name]
    compare(Preparer(ModelTokenizer(folder), family.marked), found["rows"])
    compare(Preparer(ModelTokenizer(folder), None), found["rows_without_marks"])


@pytest.mark.skipif(not (PYTHON and MODELS), reason="NX_TRAINER_MODEL is not set")
@pytest.mark.parametrize("folder", MODELS)
def test_the_worker_gives_the_same_for_a_real_model(tmp_path: Path, folder: str) -> None:
    found = ask_the_worker(Path(folder), tmp_path)
    compare(Preparer(ModelTokenizer(Path(folder)), found["marked"]), found["rows"])


# --- What a person sees ----------------------------------------------------------------------------


@pytest.mark.parametrize("name", FAMILIES)
def test_only_the_answers_and_their_end_marks_count(tmp_path: Path, name: str) -> None:
    preview = look(tmp_path, TWO, name)
    end = FAMILIES[name].special["eos_token"]
    assert [text.strip() for text in counted(preview)] == [
        f"The insurer.{end}",
        counted(preview)[1].strip(),
    ]
    assert counted(preview)[1].strip().startswith("Yes.")
    assert counted(preview)[1].endswith(end)
    assert preview.fate is Fate.WHOLE


@pytest.mark.parametrize("marks", [True, False])
def test_every_answer_of_a_conversation_is_a_part_of_its_own(tmp_path: Path, marks: bool) -> None:
    preview = preparer(tmp_path, "chatml", marks=marks).look(TWO, 2048)
    assert len(preview.sides[0].parts) == 2


def test_an_answer_that_is_only_context_does_not_count(tmp_path: Path) -> None:
    (context,) = [it for it in ROWS if it.row_id == "context"]
    assert counted(look(tmp_path, context)) == ["Yes.<|im_end|>"]


def test_a_row_in_which_nothing_counts_is_an_error(tmp_path: Path) -> None:
    (never,) = [it for it in ROWS if it.row_id == "never"]
    preview = look(tmp_path, never)
    assert preview.fate is Fate.LEFT_OUT
    assert Finding.NOTHING_COUNTS in preview.findings
    assert preview.reason
    assert "The insurer." in "".join(token.text for token in preview.sides[0].tokens)
    assert not any(token.counts for token in preview.sides[0].tokens)


def test_a_question_that_fills_the_limit_leaves_nothing_to_learn(tmp_path: Path) -> None:
    preview = look(tmp_path, ONE, limit=10)
    assert (preview.fate, Finding.NOTHING_COUNTS in preview.findings) == (Fate.LEFT_OUT, True)
    assert "longer than 10 tokens" in str(preview.reason)
    # The person still sees the whole row, with the place of the cut.
    assert counted(preview) == ["The insurer pays.<|im_end|>"]


def test_a_long_answer_is_cut(tmp_path: Path) -> None:
    whole = len(look(tmp_path, ONE).sides[0].tokens)
    preview = look(tmp_path, ONE, limit=whole - 3)
    assert (preview.fate, len(preview.sides[0].tokens)) == (Fate.CUT, whole)
    assert Finding.NOTHING_COUNTS not in preview.findings


def test_a_system_message_of_the_template_is_shown(tmp_path: Path) -> None:
    preview = look(tmp_path, ONE)
    assert Finding.ADDED_BY_TEMPLATE in preview.findings
    assert preview.added == "You are a sample assistant, made up for tests."
    for name in ("headers", "brackets"):
        assert look(tmp_path, ONE, name).added is None


def test_the_tools_and_the_system_message_of_a_row_are_not_from_the_template(
    tmp_path: Path,
) -> None:
    (system,) = [it for it in ROWS if it.row_id == "system"]
    assert look(tmp_path, system).added is None
    (tools,) = [it for it in ROWS if it.row_id == "tools"]
    assert look(tmp_path, tools).added == "You are a sample assistant, made up for tests."


@pytest.mark.parametrize("between", ["", "\n", " \n\n"])
def test_an_end_mark_that_stands_twice_is_found(tmp_path: Path, between: str) -> None:
    twice = row("twice", user("Who pays?"), answer(f"The insurer.<|im_end|>{between}"))
    ours = preparer(tmp_path, "chatml")
    preview = ours.look(twice, 2048)
    assert (Finding.MARK_TWICE in preview.findings, preview.twice) == (True, ("<|im_end|>",))
    *_, (_, totals) = ours.count([(Split.TRAIN, ONE), (Split.TRAIN, twice)], 2048)
    assert (totals[Form.CONVERSATION].marks_twice, totals[Form.CONVERSATION].twice) == (
        1,
        ["twice"],
    )


def test_a_start_mark_that_stands_twice_is_found(tmp_path: Path) -> None:
    text = row("text", answer("<|begin_of_text|>The policy pays."))
    assert look(tmp_path, text, "headers").twice == ("<|begin_of_text|>",)


def test_marks_between_two_turns_are_not_twice(tmp_path: Path) -> None:
    for name in FAMILIES:
        for it in (ONE, TWO):
            assert look(tmp_path, it, name).twice == ()


def test_a_template_that_writes_earlier_answers_in_another_way(tmp_path: Path) -> None:
    thoughts = row(
        "thoughts",
        user("Who pays?"),
        answer("Let me see.</think>The insurer."),
        user("For hail?"),
        answer("Yes."),
    )
    preview = preparer(tmp_path, "headers", marks=False).look(thoughts, 2048)
    assert Finding.ANSWERS_SKIPPED in preview.findings
    assert counted(preview) == ["Yes.<|eot_id|>"]
    # With the marks of the training library, both count.
    assert len(preparer(tmp_path, "headers").look(thoughts, 2048).sides[0].parts) == 2


def test_a_conversation_that_the_template_refuses(tmp_path: Path) -> None:
    (turns,) = [it for it in ROWS if it.row_id == "turns"]
    preview = look(tmp_path, turns, "brackets")
    assert (preview.fate, preview.sides) == (Fate.LEFT_OUT, ())
    assert "take turns" in str(preview.reason)


def test_both_answers_of_a_pair_count(tmp_path: Path) -> None:
    preview = look(tmp_path, pair("p", user("Who pays?"), better="Yes.", worse="No."))
    assert [side.name for side in preview.sides] == ["chosen", "rejected"]
    assert [counted(preview, side)[0].strip() for side in (0, 1)] == [
        "Yes.<|im_end|>",
        "No.<|im_end|>",
    ]


def test_a_long_plain_text_becomes_pieces_and_loses_nothing(tmp_path: Path) -> None:
    text = row("text", answer("The policy pays for the hail damage. " * 4))
    preview = look(tmp_path, text, limit=20)
    assert (preview.form, preview.fate) == (Form.TEXT, Fate.PIECES)
    assert all(token.counts for token in preview.sides[0].tokens)


def test_a_character_in_several_tokens_is_shown_once(tmp_path: Path) -> None:
    preview = look(tmp_path, row("signs", user("Size?"), answer("漢 😀!")))
    assert counted(preview) == ["漢 😀!<|im_end|>"]
    assert any(token.text == "" for token in preview.sides[0].tokens)


def test_a_model_without_a_chat_template(tmp_path: Path) -> None:
    tokenizer = ModelTokenizer(FAMILIES["headers"].write(tmp_path, with_template=False))
    ours = Preparer(tokenizer, None)
    with pytest.raises(Exception, match="no chat template") as refused:
        ours.look(ONE, 2048)
    assert getattr(refused.value, "code", "") == "no_chat_template"
    # Plain text has no turns, so it needs none.
    assert ours.look(row("text", answer("The policy pays.")), 2048).fate is Fate.WHOLE


def test_a_model_without_a_readable_tokenizer(tmp_path: Path) -> None:
    with pytest.raises(TokenizerNotUsableError, match=r"tokenizer\.json"):
        ModelTokenizer(tmp_path)
    (tmp_path / "tokenizer.json").write_text("{}", "utf-8")
    with pytest.raises(TokenizerNotUsableError, match="cannot be read"):
        ModelTokenizer(tmp_path)


@pytest.mark.parametrize(
    "template",
    [
        "{{ ''.__class__.__mro__ }}",
        "{% set ns = namespace(_x=1) %}{{ ns }}",
        "{{ messages.append(1) }}",
    ],
)
def test_a_template_runs_in_a_sandbox(tmp_path: Path, template: str) -> None:
    """A template comes from the internet with the model."""
    folder = FAMILIES["chatml"].write(tmp_path)
    (folder / "chat_template.jinja").write_text(template, "utf-8")
    preview = Preparer(ModelTokenizer(folder), None).look(ONE, 2048)
    assert (preview.fate, preview.sides) == (Fate.LEFT_OUT, ())


def test_totals_leave_out_rows_and_name_them(tmp_path: Path) -> None:
    rows = [(Split.TRAIN, it) for it in ROWS] + [(Split.VALIDATION, ONE)]
    *_, (done, totals) = preparer(tmp_path, "chatml").count(rows, 2048)
    chat = totals[Form.CONVERSATION]
    assert done == len(rows)
    assert (chat.train_rows, chat.validation_rows, chat.dropped_rows) == (9, 1, 1)
    assert [name for name, _ in chat.dropped] == ["never"]
    assert (totals[Form.PAIR].train_rows, totals[Form.PAIR].dropped_rows) == (2, 1)
    assert 0 < chat.answer_tokens < chat.total_tokens

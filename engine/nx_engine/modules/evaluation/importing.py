"""Reads test cases from CSV and JSONL files, and from the test part of a dataset.

A problem names the line and the field, and never the text that is in it.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import random
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from nx_engine.contracts.datasets import Citation, DatasetRow, Datasets, RowKind, Split
from nx_engine.contracts.evaluation import TestSetKind
from nx_engine.modules.evaluation.cases import (
    EXPORT_FORMAT,
    NOT_ASSIGNED,
    CaseCheck,
    CaseOrigin,
    CaseText,
    Expect,
    GraderConfig,
    GraderRule,
    How,
    Importance,
    NewCase,
    Passage,
    TextRule,
    Turn,
)

_NAMES: Mapping[str, tuple[str, ...]] = {
    "question": ("question", "input", "prompt"),
    "reference": ("reference", "answer", "expected", "expected_answer", "output"),
    "slice": ("slice", "category"),
    "critical": ("critical",),
    "blind": ("blind", "hidden"),
    "importance": ("importance",),
    "group": ("group", "document_id"),
    "passage": ("passage", "source_text", "context"),
    "document": ("document", "document_name"),
    "page": ("page",),
    "note": ("note",),
    "expect": ("expect",),
    "say": ("say", "must_say"),
    "not_say": ("not_say", "must_not_say"),
    "rules": ("rules",),
}
_YES = {"true", "yes", "1", "x", "y"}
_NO = {"", "false", "no", "0", "n"}


def hold_out(cases: Sequence[NewCase], share: float, *, seed: int) -> list[NewCase]:
    """Hide a share of the cases, chosen by chance.

    Cases of one group go to the same side, so that an open case does not give a
    blind one away. Every slice gives its share where its groups allow it.
    """
    if not 0 <= share < 1:
        raise ValueError("The share is a number from 0 up to, but not including, 1.")
    groups: dict[str, list[int]] = {}
    for index, case in enumerate(cases):
        groups.setdefault(case.group_or_document or f"single:{index}", []).append(index)
    order = sorted(groups)
    # Not for security: the seed has to give the same choice again.
    random.Random(seed).shuffle(order)
    wanted = {name: count * share for name, count in Counter(c.slice for c in cases).items()}
    blind: set[int] = set()
    for group in order:
        need = Counter(cases[i].slice for i in groups[group])
        if all(wanted[name] >= count / 2 for name, count in need.items()):
            blind.update(groups[group])
            for name, count in need.items():
                wanted[name] -= count
    return [replace(case, blind=index in blind) for index, case in enumerate(cases)]


@dataclass(frozen=True, slots=True, kw_only=True)
class Imported:
    cases: list[NewCase]
    problems: list[str]
    """Lines that were left out, with the reason."""
    places: list[str] = field(default_factory=list)
    """Where each case stands: "Line 7"."""

    @property
    def without_category(self) -> int:
        """These cases are in the slice "not assigned"."""
        return sum(case.slice == NOT_ASSIGNED for case in self.cases)

    def leave_out(self, taken: Collection[int], why: str) -> Imported:
        """The cases at these places become problems."""
        kept = [n for n in range(len(self.cases)) if n not in taken]
        return Imported(
            cases=[self.cases[n] for n in kept],
            problems=[*self.problems, *(f"{self.places[n]}: {why}" for n in sorted(taken))],
            places=[self.places[n] for n in kept],
        )

    def hide(self, share: float, *, seed: int) -> list[NewCase]:
        """Hide a share by chance. What the file itself marks as blind stays blind."""
        chosen = hold_out(self.cases, share, seed=seed)
        return [
            replace(new, blind=new.blind or old.blind)
            for new, old in zip(chosen, self.cases, strict=True)
        ]


@dataclass(frozen=True, slots=True, kw_only=True)
class ExportHead:
    """The first line of an export: what the test set is, beside its cases."""

    name: str
    kind: TestSetKind
    graders: tuple[GraderConfig, ...]
    own_graders: Mapping[str, bytes]
    """The packages that some of them need, by their kind in the other workspace."""
    grader_rule: GraderRule
    system_prompt: str | None
    blind_run_limit: int | None
    blind_cases_left_out: int


class _LineError(Exception):
    pass


def read_file(name: str, content: bytes) -> Imported:
    """The kind of file is taken from its name: .csv, .tsv, .jsonl or .ndjson."""
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return Imported(
            cases=[],
            problems=["The file is not UTF-8 text. Save it again with the encoding UTF-8."],
        )
    kind = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if kind in ("jsonl", "ndjson"):
        return _collect(_json_lines(text))
    if kind in ("csv", "tsv", "txt"):
        return _collect(_csv_lines(text))
    return Imported(
        cases=[],
        problems=["Only .csv, .tsv and .jsonl files can be read here."],
    )


def read_export(lines: Iterable[str]) -> tuple[ExportHead | None, Imported]:
    """The lines of `TestSets.export`. Without a head they are no export of ours."""
    every = [line for line in lines if line.strip()]
    found = _collect(_json_lines("\n".join(line.rstrip("\r\n") for line in every)))
    try:
        return _head(json.loads(every[0])), found
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return None, found


def _head(line: Mapping[str, Any]) -> ExportHead:
    if line["format"] != EXPORT_FORMAT:
        raise ValueError("another format")
    limit = line.get("blind_run_limit")
    return ExportHead(
        name=str(line["name"]),
        kind=TestSetKind(line.get("kind", TestSetKind.QUALITY)),
        graders=tuple(
            GraderConfig(
                id=str(one["id"]),
                kind=str(one["kind"]),
                name=str(one.get("name", "")),
                settings=dict(one.get("settings", {})),
            )
            for one in line["graders"]
        ),
        own_graders={
            str(kind): base64.b64decode(content, validate=True)
            for kind, content in line.get("own_graders", {}).items()
        },
        grader_rule=GraderRule(line.get("grader_rule", GraderRule.ALL)),
        system_prompt=_text(line.get("system_prompt")),
        blind_run_limit=int(limit) if limit else None,
        blind_cases_left_out=int(line.get("blind_cases_left_out", 0)),
    )


def _collect(lines: Iterable[tuple[int, Mapping[str, object] | str]]) -> Imported:
    cases: list[NewCase] = []
    problems: list[str] = []
    places: list[str] = []
    for number, line in lines:
        if isinstance(line, str):
            problems.append(f"Line {number}: {line}")
            continue
        try:
            cases.append(_case(line))
            places.append(f"Line {number}")
        except _LineError as problem:
            problems.append(f"Line {number}: {problem}")
    return Imported(cases=cases, problems=problems, places=places)


def _json_lines(text: str) -> Iterable[tuple[int, Mapping[str, object] | str]]:
    # Not `splitlines`: it also cuts at signs such as U+2028, which JSON has inside a text.
    for number, line in enumerate(text.split("\n"), start=1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            yield number, "this is not valid JSON."
            continue
        if not isinstance(value, dict):
            yield number, "a JSON object with named fields is needed."
        elif value.get("format") == EXPORT_FORMAT:
            continue  # The head of our own export.
        else:
            yield number, value


def _csv_lines(text: str) -> Iterable[tuple[int, Mapping[str, object] | str]]:
    head = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=head.count)
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter)
    try:
        for row in reader:
            if None in row:
                yield reader.line_num, "it has more fields than the first line has names."
            else:
                yield reader.line_num, dict(row)
    except csv.Error:
        yield reader.line_num, "the quotes or the separators are not valid from here on."


def _case(line: Mapping[str, object]) -> NewCase:
    lower = {str(name).strip().lower(): value for name, value in line.items()}

    def find(field: str) -> object:
        return next((lower[n] for n in _NAMES[field] if lower.get(n) not in (None, "")), None)

    history: tuple[Turn, ...] = ()
    question, reference = _text(find("question")), _text(find("reference"))
    if isinstance(messages := lower.get("messages"), list):
        history, question, reference = _from_messages(messages)
    if isinstance(turns := lower.get("history"), list) and turns:
        history = _turns(turns)
    if not question:
        raise _LineError("the question is missing.")
    passages = _passages(lower.get("passages"))
    if not passages and (passage := _text(find("passage"))):
        page = _text(find("page"))
        passages = (
            Passage(
                text=passage,
                document_name=_text(find("document")) or "",
                document_id=_text(lower.get("document_id")),
                page=int(page) if page and page.isdigit() else None,
            ),
        )
    importance = (_text(find("importance")) or Importance.NORMAL.value).lower()
    if importance not in {i.value for i in Importance}:
        raise _LineError("the importance has to be low, normal or high.")
    return NewCase(
        text=CaseText(
            question=question,
            reference=reference,
            history=history,
            passages=passages,
            note=_text(find("note")),
            check=_check(lower.get("check"), find),
        ),
        slice=_text(find("slice")) or NOT_ASSIGNED,
        importance=Importance(importance),
        critical=_flag(find("critical"), "critical"),
        blind=_flag(find("blind"), "blind"),
        group=_text(find("group")) or _text(find("document")),
        origin=CaseOrigin.IMPORT,
        source_name=_text(lower.get("source")),
        licence=_text(lower.get("licence")),
    )


def _check(value: object, find: Callable[[str], object]) -> CaseCheck | None:
    """What a case of a safety set, or of a set of general skills, expects: as our own export
    has it, or in columns, where several words stand with a | between them."""
    given: Mapping[str, object] = value if isinstance(value, dict) else {}
    expect = _text(given.get("expect") or find("expect"))
    if expect is None:
        return None
    if expect.lower() not in {e.value for e in Expect}:
        raise _LineError(f"“expect” has to be one of these: {', '.join(Expect)}.")

    def words(name: str) -> tuple[str, ...]:
        found = given.get(name) or find(name)
        items = found if isinstance(found, list) else (_text(found) or "").split("|")
        return tuple(word for item in items if (word := str(item).strip()))

    return CaseCheck(
        expect=Expect(expect.lower()),
        say=words("say"),
        not_say=words("not_say"),
        rules=tuple(_rules(given.get("rules") or find("rules"))),
    )


def _rules(value: object) -> Iterator[TextRule]:
    """A list, or the JSON of one in a column."""
    if isinstance(value, str) and value.strip():
        try:
            value = json.loads(value)
        except ValueError:
            raise _LineError("“rules” has to be a list in JSON.") from None
    for rule in value if isinstance(value, list) else ():
        if not isinstance(rule, dict) or not isinstance(rule.get("kind"), str):
            raise _LineError("each rule needs a kind.")
        how, amount, given = rule.get("how"), rule.get("amount"), rule.get("words") or ()
        if how is not None and how not in {h.value for h in How}:
            raise _LineError(f"“how” in a rule has to be one of these: {', '.join(How)}.")
        if amount is not None and (not isinstance(amount, int) or isinstance(amount, bool)):
            raise _LineError("the amount of a rule has to be a whole number.")
        if not isinstance(given, list | tuple):
            raise _LineError("the words of a rule have to be a list.")
        yield TextRule(
            kind=rule["kind"],
            words=tuple(str(word) for word in given),
            how=How(how) if how else None,
            amount=amount,
        )


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text.strip() or None


def _flag(value: object, name: str) -> bool:
    if isinstance(value, bool):
        return value
    word = (_text(value) or "").lower()
    if word in _YES:
        return True
    if word in _NO:
        return False
    raise _LineError(f"“{name}” has to be yes or no.")


def _turns(messages: Iterable[object]) -> tuple[Turn, ...]:
    turns: list[Turn] = []
    for message in messages:
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise _LineError("each message needs a role and a text.")
        role = message.get("role")
        if role not in ("system", "developer", "user", "assistant"):
            raise _LineError("a message has a role that test cases do not support.")
        turns.append(
            Turn(role="system" if role == "developer" else role, content=message["content"])
        )
    return tuple(turns)


def _from_messages(messages: Iterable[object]) -> tuple[tuple[Turn, ...], str, str | None]:
    """The last answer is the reference, and the last user message is the question."""
    turns = _turns(messages)
    reference = None
    if turns and turns[-1].role == "assistant":
        reference, turns = turns[-1].content.strip() or None, turns[:-1]
    if not turns or turns[-1].role != "user":
        raise _LineError("the last message before the answer has to come from the user.")
    return turns[:-1], turns[-1].content.strip(), reference


def _passages(value: object) -> tuple[Passage, ...]:
    if not isinstance(value, list):
        return ()
    known = set(Passage.__dataclass_fields__)
    found: list[Passage] = []
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise _LineError("each passage needs a text.")
        found.append(Passage(**{k: v for k, v in item.items() if k in known}))
    return tuple(found)


def cited_chunks(datasets: Datasets, version_id: str) -> set[str]:
    """The IDs of all chunks that the test part of a dataset version rests on."""
    rows = datasets.iter_rows(version_id, split=Split.TEST)
    return {citation.chunk_id for row in rows for citation in row.citations}


def from_dataset(
    datasets: Datasets, version_id: str, *, texts: Mapping[str, str] | None = None
) -> Imported:
    """Take the test part of a dataset version. `texts` holds the passage of each chunk ID."""
    texts = texts or {}
    cases: list[NewCase] = []
    problems: list[str] = []
    places: list[str] = []
    for row in datasets.iter_rows(version_id, split=Split.TEST):
        try:
            cases.append(_from_row(row, texts))
            places.append(f"Row {row.position + 1}")
        except _LineError as problem:
            problems.append(f"Row {row.position + 1}: {problem}")
    return Imported(cases=cases, problems=problems, places=places)


def _from_row(row: DatasetRow, texts: Mapping[str, str]) -> NewCase:
    if row.kind is not RowKind.CHAT:
        raise _LineError("a preference row has no single right answer, so it is not a test case.")
    if row.tools or any(m.tool_calls or m.role == "tool" for m in row.messages):
        raise _LineError("test cases with tools are not supported yet.")
    history, question, reference = _from_messages(
        [{"role": m.role, "content": m.content} for m in row.messages]
    )
    if not question:
        raise _LineError("the question is missing.")
    return NewCase(
        text=CaseText(
            question=question,
            reference=reference,
            history=history,
            passages=tuple(_passage(c, texts.get(c.chunk_id, "")) for c in row.citations),
        ),
        slice=row.category or NOT_ASSIGNED,
        origin=CaseOrigin.DATASET,
        source_ref=row.row_id,
    )


def _passage(citation: Citation, text: str) -> Passage:
    return Passage(
        text=text,
        document_name=citation.document_name,
        document_id=citation.document_id,
        document_version=citation.document_version,
        chunk_id=citation.chunk_id,
        chunk_digest=citation.chunk_digest,
        page=citation.page,
        heading=citation.heading,
    )

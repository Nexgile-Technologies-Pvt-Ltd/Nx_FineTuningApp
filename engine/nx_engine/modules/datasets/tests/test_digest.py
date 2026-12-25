from __future__ import annotations

from dataclasses import replace

from hypothesis import given
from hypothesis import strategies as st

from nx_engine.contracts.datasets import (
    Citation,
    Message,
    NewRow,
    RowKind,
    RowOrigin,
    Split,
    TeacherRecord,
)
from nx_engine.modules.datasets.digest import content_digest, version_digest

messages = st.builds(
    Message,
    role=st.sampled_from(["system", "user", "assistant", "tool"]),
    content=st.none() | st.text(),
)
rows = st.builds(
    NewRow,
    kind=st.just(RowKind.CHAT),
    messages=st.lists(messages, min_size=1, max_size=4).map(tuple),
    origin=st.sampled_from(RowOrigin),
    category=st.none() | st.text(max_size=5),
    split=st.sampled_from(Split),
    synthetic=st.booleans(),
)


@given(st.lists(rows, max_size=8))
def test_the_same_rows_in_the_same_order_give_the_same_digest(sample: list[NewRow]) -> None:
    first = version_digest(content_digest(r) for r in sample)
    second = version_digest([content_digest(replace(r)) for r in sample])
    assert first == second


@given(st.lists(rows, min_size=2, max_size=8, unique_by=content_digest), st.randoms())
def test_another_order_gives_another_digest(sample: list[NewRow], random: object) -> None:
    turned = [*sample[1:], sample[0]]
    assert version_digest(map(content_digest, sample)) != version_digest(
        map(content_digest, turned)
    )


@given(rows, rows)
def test_two_rows_share_a_digest_only_when_they_are_equal(a: NewRow, b: NewRow) -> None:
    assert (content_digest(a) == content_digest(b)) == (a == b)


def test_names_and_ids_of_a_source_are_not_part_of_the_digest() -> None:
    source = Citation(
        chunk_id="c1",
        chunk_digest="x",
        document_id="d1",
        document_name="old.pdf",
        document_version="1",
        document_digest="y",
        folder="/old",
    )
    row = NewRow(
        kind=RowKind.CHAT,
        messages=(Message(role="user", content="Hi"),),
        origin=RowOrigin.TEACHER,
        citations=(source,),
    )
    moved = replace(
        row, citations=(replace(source, chunk_id="c2", document_name="new.pdf", folder="/new"),)
    )
    changed = replace(row, citations=(replace(source, chunk_digest="z"),))
    assert content_digest(row) == content_digest(moved)
    assert content_digest(row) != content_digest(changed)


def test_the_teacher_is_part_of_the_digest() -> None:
    teacher = TeacherRecord(
        model_id="m", provider="p", terms_version="1", prompt_version="1", approver="a"
    )
    row = NewRow(
        kind=RowKind.CHAT,
        messages=(Message(role="user", content="Hi"),),
        origin=RowOrigin.TEACHER,
        teacher=teacher,
    )
    other = replace(row, teacher=replace(teacher, terms_version="2"))
    assert content_digest(row) != content_digest(other)


def test_the_digest_does_not_change_between_releases() -> None:
    """If this fails, digests stored by older versions no longer match. Raise `SCHEMA`."""
    row = NewRow(
        kind=RowKind.CHAT,
        messages=(Message(role="user", content="Grüße?"),),
        origin=RowOrigin.PERSON,
    )
    assert content_digest(row) == "787383aa57981064f44832bab09ead530812f1995a18753a177f1ab35d6c806f"
    assert (
        version_digest([content_digest(row)])
        == "294ce92b9eb48ac88d9ef7b10e291aa3862f1e1a57d870df3ff031071506133b"
    )

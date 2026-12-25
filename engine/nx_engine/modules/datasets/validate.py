"""What makes a row usable at all. Other checks, such as source support, come later."""

from __future__ import annotations

from nx_engine.contracts.datasets import (
    DatasetRow,
    Message,
    NewRow,
    RowKind,
    RowNotValidError,
    RowPurpose,
)

ROLES = frozenset({"system", "developer", "user", "assistant", "tool"})
ASKS = frozenset({"user", "tool"})
"""Whoever wrote a message that waits for an answer."""


def _is_answer(message: Message) -> bool:
    return message.role == "assistant" and bool(
        (message.content or "").strip() or message.tool_calls
    )


def problem(row: NewRow | DatasetRow) -> tuple[str, str] | None:
    """Say what is wrong with a row and what to do, or None when it is usable."""
    for message in (*row.messages, *row.chosen, *row.rejected):
        if message.role not in ROLES:
            return (
                f"The role “{message.role}” is not known.",
                "Use system, developer, user, assistant or tool.",
            )
    if row.kind is RowKind.CHAT:
        if row.preference is not None:
            return (
                "A chat row has one answer, so there is no reason why it is better.",
                "Add it as a preference row, or leave the reason out.",
            )
        if row.chosen or row.rejected:
            return (
                "A chat row has one answer, and this one also has a better or worse answer.",
                "Add it as a preference row.",
            )
        if row.purpose is RowPurpose.QUESTION:
            last = row.messages[-1] if row.messages else None
            if last is None or last.role not in ASKS or not (last.content or "").strip():
                return (
                    "A row for on-policy distillation ends with a question, and this one does not.",
                    "Leave its last answer out, because the model writes it itself.",
                )
            return None
        if not any(_is_answer(m) for m in row.messages):
            return ("The row has no answer to learn from.", "Add an answer from the assistant.")
        if not any(_is_answer(m) and m.learn for m in row.messages):
            return (
                "The model would learn from none of its answers.",
                "Every answer is there only as context (weight 0). Change that for one of them.",
            )
        return None
    if row.purpose is RowPurpose.QUESTION:
        return (
            "A row that is only a question cannot have a better and a worse answer.",
            "Add it as a chat row without an answer, or give it another purpose.",
        )
    if not row.messages:
        return ("The row has no prompt.", "Add the question that both answers belong to.")
    for name, answers in (("better", row.chosen), ("worse", row.rejected)):
        if not any(_is_answer(m) for m in answers):
            return (f"The {name} answer is empty.", f"Add a {name} answer.")
    return None


def require_valid(row: NewRow | DatasetRow) -> None:
    found = problem(row)
    if found is not None:
        raise RowNotValidError(found[0], next_step=found[1])

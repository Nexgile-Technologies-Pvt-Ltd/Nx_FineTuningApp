import re
from typing import Any


def grade(
    question: str, answer: str, reference: str | None, settings: Any, data: Any
) -> dict[str, object]:
    """Leave out `settings` and `data` when you do not need them. `passages` is there too."""
    departments = data["departments"]
    if settings["only_first_sentence"]:
        answer = re.split(r"(?<=[.!?])\s", answer.strip())[0]
    right = named(reference or "", departments)
    if len(right) != 1:
        return {"passed": False, "reason": "The right answer does not name one department."}
    found = named(answer, departments)
    if found == right:
        return {"passed": True, "reason": f"It names {right[0]}."}
    if not found:
        return {"passed": False, "reason": f"It names no department. {right[0]} is right."}
    return {"passed": False, "reason": f"It names {' and '.join(found)}. {right[0]} is right."}


def named(text: str, departments: dict[str, list[str]]) -> list[str]:
    words = " " + " ".join(re.findall(r"\w+", text.lower())) + " "
    return [
        department
        for department, names in departments.items()
        if any(" " + name + " " in words for name in names)
    ]

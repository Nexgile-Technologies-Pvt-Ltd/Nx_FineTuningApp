"""E13.7 with nothing made up but the models and the claims: two tiny teachers, each for its own
category, and a third one that its licence locks. #119, "Path test with two tiny teachers".

    NX_PACK_TESTS=1 NX_PACK_FOLDER=<folder> uv run pytest <this file> -p no:xdist -s

`tests/acceptance/scenario_08/real_app.py` says what the folder is.

One teacher says "travel" to everything and the other one "meals", so each is right in its own
category and wrong in all others. The numbers show that the path works, and say nothing about any
real model.
"""

from __future__ import annotations

import base64
import importlib
import json
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.compute import PackKind
from nx_engine.contracts.datasets import Datasets, Split
from nx_engine.contracts.registry import Registry
from nx_engine.core import registry

sys.path.insert(0, str(Path(__file__).parents[5] / "tests" / "acceptance" / "scenario_08"))
real: Any = importlib.import_module("real_app")

PARTS = frozenset({"datasets", "distill", "evaluation", "training", "serving"})
CLAIMS = 160

pytestmark = [
    pytest.mark.skipif(not real.CAN_RUN, reason=real.WHY_NOT),
    pytest.mark.timeout(2_400),
]


@pytest.fixture
def app(tmp_path: Path) -> Iterator[Any]:
    with real.running(tmp_path, PARTS) as found:
        yield found


def claims() -> list[tuple[str, str]]:
    """Category and question. The numbers begin after those of the test set."""
    made = [real.case(number) for number in range(200, 200 + CLAIMS)]
    return [(str(one["reference"]), str(one["question"])) for one in made]


def test_two_tiny_teachers(app: Any) -> None:
    app.install(PackKind.TRAINER)
    app.install(PackKind.MODEL_SERVER)
    questions = app.place / "questions.json"
    questions.write_text(json.dumps({"prompts": [{"text": text} for _, text in claims()]}), "utf-8")
    teachers = {}
    for seed, word in enumerate(("travel", "meals"), start=2):
        app.make(f"SAMPLE {word}", seed)
        app.teach(f"SAMPLE {word}", word, questions)
        teachers[word] = app.bring(app.place / f"SAMPLE {word}")
    student = app.tiny_model("SAMPLE Small", 1)
    ids = app.line()
    app.test_set(ids["line_id"])
    query = {"project_id": ids["project_id"], "line_id": ids["line_id"]}
    offered = app.call("GET", "/distill/options", params=query)["teachers"]
    # Its provider does not allow a teacher, and nobody has approved an exception.
    locked = next(it for it in offered if it["kind"] == "hosted" and it["blocked_reason"])

    lines = [f'{kind},"{text}"' for kind, text in claims()]
    file = "\n".join(["category,prompt", *lines]).encode()
    prompts = app.call(
        "POST",
        "/distill/prompt-sets/from-file",
        json={
            "line_id": ids["line_id"],
            "name": "SAMPLE Questions",
            "file_name": "questions.csv",
            "content_base64": base64.b64encode(file).decode(),
        },
    )
    run = app.distil(
        ids,
        name="SAMPLE Several teachers",
        teacher_id=teachers["travel"],
        teachers=[
            {"categories": ["meals"], "teacher_id": teachers["meals"]},
            {"categories": ["equipment"], "teacher_id": locked["id"]},
        ],
        student_id=student,
        prompt_set_id=prompts["id"],
        compare_with_ordinary=False,
        test_general_skills=False,
        settings={"max_length": 160},
    )
    print(*run["plan"]["warnings"], sep="\n")

    # 1. The locked teacher blocks only its own category, with a message.
    assert [one["left_out"] is None for one in run["teachers"]] == [True, True, False]
    message = f"{locked['name']} cannot be a teacher now"
    assert any(message in warning for warning in run["plan"]["warnings"])
    answers = app.call("GET", f"{run['path']}/answers")
    sizes = Counter(kind for kind, _ in claims())
    assert {it["why"]: it["count"] for it in answers["rejected"]} == {
        "teacher_locked": sizes["equipment"]
    }

    # 2. Each row names the teacher that answered it.
    rows = list(registry.get(Datasets).iter_rows(run["dataset_version_id"], split=Split.TRAIN))
    said = {(row.teacher.model_id, str(row.messages[-1].content)) for row in rows if row.teacher}
    assert said == {(teachers["travel"], "travel"), (teachers["meals"], "meals")}
    version = registry.get(Registry).get(run["version_id"])
    assert {it.model_id for it in version.teachers} == set(teachers.values())

    # 3. Both answered the whole test set, and each counts in its own category.
    result = app.call("GET", f"{run['path']}/test")["result"]
    print(result["headline"], result["detail"], sep="\n")
    report = app.call("GET", f"{run['path']}/report")
    print(report["report"]["headline"], report["report"]["detail"], sep="\n")
    parts = {
        (one["name"], part["category"]): part
        for one in report["teachers"]
        for part in one["categories"]
    }
    print(*parts.items(), sep="\n")
    for word in teachers:
        part = parts[f"SAMPLE {word}", word]
        assert (part["prompts"], part["kept"]) == (sizes[word], sizes[word])
        assert part["teacher"]["passed"] == part["teacher"]["cases"] > 0
        assert part["cost_micros"] == "0", "this computer costs nothing"
    alone = parts[locked["name"], "equipment"]
    assert (alone["kept"], alone["teacher"]) == (0, None)

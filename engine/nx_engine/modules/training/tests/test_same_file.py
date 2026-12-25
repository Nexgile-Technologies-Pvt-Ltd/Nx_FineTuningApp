"""The launch screen and a program get the same run file for the same choices (TRN-8).

`launch-choices.json` stands between the two halves of this proof: the test of the screen shows
that the screen sends exactly this, and these tests show what the engine makes of it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OTHER_STUDENT_ID
from nx_engine.fakes.datasets import CHAT_VERSION_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from .conftest import Lab

FIXTURES = Path(__file__).parents[5] / "fixtures" / "training"
OPTIONS = FIXTURES / "launch-options.json"
CHOICES = FIXTURES / "launch-choices.json"
RUN_FILE = FIXTURES / "launch-run-file.yaml"


def compare(path: Path, text: str) -> None:
    if os.environ.get("NX_UPDATE_FIXTURES"):
        path.write_text(text, encoding="utf-8", newline="\n")
    assert path.read_text(encoding="utf-8") == text, f"see {FIXTURES / 'README.md'}"


def test_the_screen_starts_with_what_the_api_answers(lab: Lab) -> None:
    options = lab.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    compare(OPTIONS, json.dumps(options, indent=2, ensure_ascii=False) + "\n")


def test_the_screen_and_a_program_get_the_same_run_file(lab: Lab) -> None:
    from_screen = json.loads(CHOICES.read_text(encoding="utf-8"))
    from_program: dict[str, Any] = {
        "project_id": CLAIMS_PROJECT_ID,
        "line_id": CLAIMS_LINE_ID,
        "name": "Sample launch",
        "candidates": [{"model_id": OPEN_STUDENT_ID}, {"model_id": OTHER_STUDENT_ID}],
        "precision": {"weights_bits": 4},
        "stages": [
            {
                "method": "sft",
                "dataset_version_id": CHAT_VERSION_ID,
                "settings": {"epochs": 2, "learning_rate": 1e-4},
            }
        ],
    }
    screen, program = (
        lab.post("/plan", body)["candidates"] for body in (from_screen, from_program)
    )
    assert [c["run_file"] for c in screen] == [c["run_file"] for c in program]
    assert [c["digest"] for c in screen] == [c["digest"] for c in program]
    compare(RUN_FILE, screen[0]["run_file"])

    # What was started has exactly the file that the plan showed.
    confirmed = {"choices": from_screen, "confirmed": [c["digest"] for c in screen]}
    launch = lab.post("/launches", confirmed, status=201)
    started = lab.client.get(f"{lab.api}/runs/{launch['runs'][0]['id']}/file").text
    assert started == RUN_FILE.read_text(encoding="utf-8")

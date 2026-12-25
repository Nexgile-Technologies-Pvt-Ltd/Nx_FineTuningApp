"""The start screen and a program get the same run file for the same choices (DST-1, TRN-15).

`start-choices.json` stands between the two halves of this proof: the test of the screen shows
that the screen sends exactly this, and these tests show what the engine makes of it.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from nx_engine.fakes.catalogue import OPEN_STUDENT_ID, OPEN_TEACHER_ID
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID
from nx_engine.modules.distill import api

from .conftest import Bench

FIXTURES = Path(__file__).parents[5] / "fixtures" / "distill"
OPTIONS = FIXTURES / "start-options.json"
CHOICES = FIXTURES / "start-choices.json"
RUN_FILE = FIXTURES / "start-run-file.yaml"
SET_ID = "01900000-0000-7000-8000-0000000d5e70"
"""Stands in the files for the ID of the prompts, which is a new one each time."""


def compare(path: Path, text: str) -> None:
    if os.environ.get("NX_UPDATE_FIXTURES"):
        path.write_text(text, encoding="utf-8", newline="\n")
    assert path.read_text(encoding="utf-8") == text, f"see {FIXTURES / 'README.md'}"


def test_the_screen_starts_with_what_the_api_answers(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "on_policy_is_there", lambda: True)  # As soon as the trainer knows it.
    options = bench.get("/options", project_id=CLAIMS_PROJECT_ID, line_id=CLAIMS_LINE_ID)
    compare(OPTIONS, json.dumps(options, indent=2, ensure_ascii=False) + "\n")


def test_the_screen_and_a_program_get_the_same_run_file(bench: Bench) -> None:
    set_id = bench.questions(400)
    from_screen = json.loads(CHOICES.read_text(encoding="utf-8").replace(SET_ID, set_id))
    from_program: dict[str, Any] = {
        "project_id": CLAIMS_PROJECT_ID,
        "line_id": CLAIMS_LINE_ID,
        "teacher_id": OPEN_TEACHER_ID,
        "student_id": OPEN_STUDENT_ID,
        "prompt_set_id": set_id,
        "budget": {"amount": "25.00", "currency": "USD"},
        "use_prompts": 200,
        "precision": {"weights_bits": 4},
        "settings": {"epochs": 2, "learning_rate": 1e-4},
    }
    screen, program = bench.plan(from_screen), bench.plan(from_program)
    assert screen["digest"] == program["digest"]
    assert screen["run_file"] == program["run_file"]
    compare(RUN_FILE, screen["run_file"].replace(set_id, SET_ID))

    # What was started has exactly the file that the plan showed.
    run = bench.start(from_screen)
    started = bench.client.get(f"{bench.api}/runs/{run['id']}/file").text
    assert started == screen["run_file"]

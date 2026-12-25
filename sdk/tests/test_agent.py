"""What the tools of an agent do before and after they ask the app. `tests/api/test_agents.py` has the rest."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import pytest

from ..nx_finetuning import Client
from ..nx_finetuning.agent import LARGEST, TOOLS, Toolbox, fitted, link_to
from .conftest import App, refusal

SAMPLE = "SAMPLE text of a document. "


def test_a_small_answer_stays_whole() -> None:
    data = {"items": [{"name": "Größe"}], "more": None}
    text, is_whole = fitted(data)
    assert is_whole and json.loads(text) == data and "Größe" in text


@pytest.mark.parametrize(
    "data",
    [
        {"text": SAMPLE * 5000},
        {"items": [{"id": str(number), "text": SAMPLE * 50} for number in range(500)]},
        [{str(number): SAMPLE * 9 for number in range(400)} for _ in range(300)],
        {str(number): SAMPLE for number in range(100_000)},
    ],
)
def test_a_large_answer_is_cut_and_says_so(data: object) -> None:
    text, is_whole = fitted(data)
    assert not is_whole and len(text) <= LARGEST
    assert "more characters)" in text or " more)" in text or "left_out" in text
    json.loads(text)


def test_a_large_answer_comes_with_a_link(app: App, nx: Client) -> None:
    app.answers["POST /api/agent-calls"] = {}
    app.answers["GET /sources/documents/D1/text"] = {"text": SAMPLE * 5000}
    answer = Toolbox(nx, ".").use("read_document", document_id="D1")
    assert "This is only a part" in answer.text and len(answer.text) < LARGEST + 1000
    assert "nx-finetuningapp://open?path=%2Fsources%2Fdocuments%2FD1" in answer.text


def test_nothing_happens_when_the_log_refuses(app: App, nx: Client) -> None:
    app.answers["POST /api/agent-calls"] = refusal(503, "security.audit_unavailable")
    answer = Toolbox(nx, ".").use("list_projects")
    assert answer.is_error and not app.called("GET /projects")


def test_the_values_of_a_tool_do_not_go_into_the_log(app: App, nx: Client) -> None:
    app.answers["POST /api/agent-calls"] = {}
    Toolbox(nx, ".").use("read_document", document_id="SAMPLE-PRIVATE")
    [call] = app.called("POST /api/agent-calls")
    assert call.json["tool"] == "read_document" and "PRIVATE" not in str(call.json)


def test_slow_work_goes_on_behind_an_id(app: App, nx: Client, tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("SAMPLE")
    app.answers |= {
        "POST /api/agent-calls": {},
        "POST /sources/uploads": {"source_id": "s1", "batch_id": "b1"},
        "PUT /sources/uploads/s1/b1/file": {},
        "POST /sources/uploads/s1/b1/finish": {"job_id": "j1"},
        "GET /core/jobs/j1": {"id": "j1", "title": "Reading", "state": "running"},
    }
    box = Toolbox(nx, tmp_path, wait=0.2)
    text = box.use("upload_documents", project_id="p1", path=".").text
    assert "It goes on" in text
    [work_id] = re.findall(r'"work_id": "(\w+)"', text)
    app.answers["GET /core/jobs/j1"] = {"id": "j1", "title": "Reading", "state": "succeeded"}
    until = time.monotonic() + 20
    while '"running"' in (text := box.use("check_on", kind="work", id=work_id).text):
        assert time.monotonic() < until
        time.sleep(0.05)
    assert '"succeeded"' in text
    assert box.use("check_on", kind="work", id="unknown").is_error


def test_the_link_names_the_server_of_a_team() -> None:
    assert link_to("http://127.0.0.1:17861", "/x") == "nx-finetuningapp://open?path=%2Fx"
    assert link_to("https://nx.example.com", "/x").endswith("&server=https%3A%2F%2Fnx.example.com")


def test_every_tool_has_a_text_for_the_agent() -> None:
    for tool in TOOLS:
        about = getattr(Toolbox, tool.name).__doc__ or ""
        assert 20 < len(about) < 700, tool.name

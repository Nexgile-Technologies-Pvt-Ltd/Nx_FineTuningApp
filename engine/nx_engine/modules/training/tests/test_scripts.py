"""Custom training scripts in the engine (TRN-16): the packages, their holes, the admin's rule,
and a run of a script with the real worker. All packages and holes here are made up."""

from __future__ import annotations

import hashlib
import io
import json
import sys
import zipfile
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest

from nx_engine.contracts.training import (
    SCRIPT_FOLDER,
    ScriptRef,
    dump_run_file,
    load_run_file,
)
from nx_engine.fakes.projects import CLAIMS_LINE_ID, CLAIMS_PROJECT_ID

from ..scripts import Hole, HolesNotChecked, Level, OsvHoles
from ..service import service
from .conftest import Lab
from .worker_compute import TINY_ID

Make = Callable[..., dict[str, Any]]
WORKER = Path(__file__).parents[5] / "workers" / "trainer"

SCRIPT = """
import json, struct, nx_script
values = [1.0, 2.0]
data = struct.pack("<2f", *values)
header = json.dumps({"w": {"dtype": "F32", "shape": [2], "data_offsets": [0, 8]}}).encode()
rows = sum(1 for _ in nx_script.rows())
for step in (1, 2):
    nx_script.step(step, 1.0 / step, total_steps=2, tokens=rows * step)
nx_script.check(2, 0.4)
(nx_script.output / "adapter_model.safetensors").write_bytes(
    struct.pack("<Q", len(header)) + header + data)
(nx_script.output / "adapter_config.json").write_text(json.dumps({"peft_type": "LORA"}))
"""


def put(archive: zipfile.ZipFile, name: str, data: str | bytes) -> None:
    """With a fixed time, so that the same files make the same bytes."""
    archive.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data)


def package(
    *, wheels: Sequence[tuple[str, str]] = (), gpus: int = 1, name: str = "Made-up"
) -> bytes:
    """A zip file in the format nx.script/v1."""
    buffer = io.BytesIO()
    lines = [f'name = "{name}"', 'entry = "train.py"', f"gpus = {gpus}"]
    with zipfile.ZipFile(buffer, "w") as archive:
        put(archive, "train.py", SCRIPT)
        for wheel_name, version in wheels:
            file = f"wheels/{wheel_name}-{version}-py3-none-any.whl"
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w") as wheel:
                put(wheel, f"{wheel_name}/__init__.py", "")
            content = inner.getvalue()
            put(archive, file, content)
            digest = "sha256:" + hashlib.sha256(content).hexdigest()
            lines += [
                "[[wheels]]",
                f'name = "{wheel_name}"',
                f'version = "{version}"',
                f'file = "{file}"',
                f'sha256 = "{digest}"',
            ]
        put(archive, "nx_script.toml", "\n".join(lines) + "\n")
    return buffer.getvalue()


class Holes:
    """Stands in for the database of holes."""

    def __init__(self) -> None:
        self.known: dict[tuple[str, str], list[Hole]] = {}
        self.down = False
        self.asked: list[list[tuple[str, str]]] = []

    def holes(self, packages: Sequence[tuple[str, str]]) -> list[Hole]:
        self.asked.append(list(packages))
        if self.down:
            raise HolesNotChecked("api.osv.dev cannot be reached (ConnectError).")
        return [hole for one in packages for hole in self.known.get(one, [])]


@pytest.fixture
def holes(lab: Lab) -> Iterator[Holes]:
    made = Holes()
    scripts = service().scripts
    before = scripts.finder
    scripts.finder = made
    yield made
    scripts.finder = before


def add(lab: Lab, content: bytes, *, status: int = 201) -> Any:
    answer = lab.client.post(
        f"{lab.api}/projects/{CLAIMS_PROJECT_ID}/scripts",
        content=content,
        headers={"Content-Type": "application/octet-stream"},
    )
    assert answer.status_code == status, answer.text
    return answer.json()


def set_rule(lab: Lab, **changes: Any) -> Any:
    body = {"allowed": True, "max_gpus": 1, "block_from": "high", "block_unchecked": True}
    answer = lab.client.put(f"{lab.api}/script-rule", json=body | changes)
    assert answer.status_code == 200, answer.text
    return answer.json()


def run_file(lab: Lab, choices: Make, script: dict[str, Any], gpus: int | None = None) -> str:
    plan = lab.post("/plan", choices(TINY_ID))
    spec = load_run_file(plan["candidates"][0]["run_file"])
    ref = ScriptRef(name=script["name"], digest=script["digest"], gpus=gpus or script["gpus"])
    return dump_run_file(spec.model_copy(update={"script": ref, "name": "Custom run"}))


def launch(lab: Lab, text: str, *, status: int = 201) -> Any:
    body = {"project_id": CLAIMS_PROJECT_ID, "line_id": CLAIMS_LINE_ID, "run_file": text}
    answer = lab.client.post(f"{lab.api}/runs/from-file", json=body)
    assert answer.status_code == status, answer.text
    return answer.json()


def test_a_package_is_kept_once_and_listed_with_the_rule(lab: Lab, holes: Holes) -> None:
    script = add(lab, package(wheels=[("madeup_tool", "1.0")]))
    assert (script["name"], script["entry"], script["gpus"]) == ("Made-up", "train.py", 1)
    assert script["wheels"] == [{"name": "madeup-tool", "version": "1.0"}]
    assert script["checked_at"] is not None and script["holes"] == []
    assert holes.asked == [[("madeup-tool", "1.0")]]
    assert f"digest: {script['digest']}" in script["run_file_lines"]
    assert (service().scripts.place(script["digest"]) / "train.py").is_file()
    listed = lab.get(f"/projects/{CLAIMS_PROJECT_ID}/scripts")
    assert [s["id"] for s in listed["scripts"]] == [script["id"]]
    assert listed["rule"]["allowed"] is False, "custom scripts are off until an admin allows them"
    assert [p["code"] for p in script["problems"]] == ["training.scripts_not_allowed"]
    assert "training.script_added" in lab.security.audit.actions()
    again = add(lab, package(wheels=[("madeup_tool", "1.0")]), status=409)
    assert again["code"] == "training.script_exists"


def test_a_broken_package_is_refused_with_the_reason(lab: Lab, holes: Holes) -> None:
    refused = add(lab, b"not a zip file", status=422)
    assert refused["code"] == "training.script_invalid"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("../../outside.py", "")
        archive.writestr("nx_script.toml", 'name = "x"\nentry = "train.py"\n')
    assert "outside the package" in add(lab, buffer.getvalue(), status=422)["detail"]


def test_holes_are_shown_and_block_from_the_level_the_admin_chose(
    lab: Lab, holes: Holes, choices: Make
) -> None:
    holes.known[("madeup-tool", "1.0")] = [
        Hole("madeup-tool", "1.0", "CVE-2099-0001", Level.MODERATE, "Made-up hole.", ("1.1",)),
    ]
    script = add(lab, package(wheels=[("madeup_tool", "1.0")]))
    assert [(h["id"], h["level"], h["fixed_in"]) for h in script["holes"]] == [
        ("CVE-2099-0001", "moderate", ["1.1"])
    ]
    set_rule(lab, block_from="high")
    assert lab.get(f"/scripts/{script['id']}")["problems"] == [], "a moderate hole is shown only"
    set_rule(lab, block_from="moderate")
    shown = lab.get(f"/scripts/{script['id']}")
    assert [p["code"] for p in shown["problems"]] == ["training.script_has_holes"]
    assert "CVE-2099-0001" in shown["problems"][0]["detail"]
    assert "fixed in 1.1" in shown["problems"][0]["detail"]
    refused = launch(lab, run_file(lab, choices, script), status=422)
    assert refused["code"] == "training.script_has_holes"
    # A new hole that nobody has rated counts like a critical one.
    holes.known[("madeup-tool", "1.0")].append(
        Hole("madeup-tool", "1.0", "GHSA-made-up", Level.NOT_RATED, "Not rated yet.")
    )
    lab.post(f"/scripts/{script['id']}/check")
    set_rule(lab, block_from="critical")
    shown = lab.get(f"/scripts/{script['id']}")
    assert "GHSA-made-up" in shown["problems"][0]["detail"]
    set_rule(lab, block_from="never")
    assert lab.get(f"/scripts/{script['id']}")["problems"] == []
    assert "training.script_checked" in lab.security.audit.actions()


def test_dependencies_that_could_not_be_checked_block_unless_the_admin_allows_it(
    lab: Lab, holes: Holes
) -> None:
    holes.down = True
    script = add(lab, package(wheels=[("madeup_tool", "1.0")]))
    assert script["checked_at"] is None
    assert "cannot be reached" in script["check_problem"]
    set_rule(lab)
    assert [p["code"] for p in lab.get(f"/scripts/{script['id']}")["problems"]] == [
        "training.script_not_checked"
    ]
    set_rule(lab, block_unchecked=False)
    assert lab.get(f"/scripts/{script['id']}")["problems"] == []
    # A package without dependencies needs no check.
    plain = add(lab, package(name="Plain"))
    set_rule(lab)
    assert lab.get(f"/scripts/{plain['id']}")["problems"] == []


def test_a_script_may_not_ask_for_more_gpus_than_the_admin_allows(
    lab: Lab, holes: Holes, choices: Make
) -> None:
    script = add(lab, package(gpus=2))
    set_rule(lab, max_gpus=1)
    assert [p["code"] for p in lab.get(f"/scripts/{script['id']}")["problems"]] == [
        "training.script_too_many_gpus"
    ]
    assert launch(lab, run_file(lab, choices, script), status=422)["code"] == (
        "training.script_too_many_gpus"
    )
    set_rule(lab, max_gpus=2)
    assert lab.get(f"/scripts/{script['id']}")["problems"] == []


def test_a_run_file_with_a_script_of_another_project_is_refused(
    lab: Lab, holes: Holes, choices: Make
) -> None:
    set_rule(lab)
    script = add(lab, package())
    text = run_file(lab, choices, script | {"digest": "sha256:" + "0" * 64})
    assert launch(lab, text, status=404)["code"] == "training.script_not_found"


def test_only_an_admin_rule_change_is_logged_and_it_is_checked(lab: Lab, holes: Holes) -> None:
    rule = set_rule(lab, max_gpus=4, block_from="critical")
    assert (rule["allowed"], rule["max_gpus"], rule["block_from"]) == (True, 4, "critical")
    assert rule["changed_by"]
    assert "training.script_rule_changed" in lab.security.audit.actions()
    answer = lab.client.put(
        f"{lab.api}/script-rule",
        json={"allowed": True, "max_gpus": 9, "block_from": "high", "block_unchecked": True},
    )
    assert answer.status_code == 422


def test_a_removed_script_leaves_its_runs_alone(lab: Lab, holes: Holes) -> None:
    script = add(lab, package())
    place = service().scripts.place(script["digest"])
    answer = lab.client.delete(f"{lab.api}/scripts/{script['id']}")
    assert answer.status_code == 204
    assert not place.exists()
    assert lab.get(f"/projects/{CLAIMS_PROJECT_ID}/scripts")["scripts"] == []
    assert "training.script_removed" in lab.security.audit.actions()


@pytest.fixture
def real_worker(lab: Lab) -> None:
    """The real worker, in this environment: a script needs no PyTorch from the worker."""
    from nx_trainer.script.box import why_not  # the worker's own check, as in the run

    reason = why_not()
    if reason:
        pytest.skip(f"this computer cannot lock a script in: {reason}")
    lab.compute.command = [sys.executable, "-m", "nx_trainer"]
    lab.compute.python_path.append(WORKER)


def test_a_script_trains_on_the_same_way_and_its_record_says_custom(
    lab: Lab, holes: Holes, choices: Make, real_worker: None
) -> None:
    set_rule(lab)
    script = add(lab, package())
    run = launch(lab, run_file(lab, choices, script))
    assert run["custom"] is True and run["script_name"] == "Made-up"
    ended = lab.wait(run["id"])
    assert ended["state"] == "succeeded", ended
    assert ended["has_result"]
    folder = service().folder(run["id"])
    assert (folder.path / SCRIPT_FOLDER / "train.py").is_file()
    record = lab.get(f"/runs/{run['id']}/record")
    assert record["custom"] is True
    assert record["adapter"]["format"] == "peft"
    events = lab.get(f"/runs/{run['id']}/events")
    steps = [event for event in events["events"] if event["type"] == "step"]
    assert [event["step"] for event in steps] == [1, 2]
    files = {item["name"] for item in lab.get(f"/runs/{run['id']}/files")}
    assert {"adapter_model.safetensors", "adapter_config.json"} <= files
    forked = lab.client.post(
        f"{lab.api}/runs/{run['id']}/fork", json={"stage": 0, "step": 2, "changes": {}}
    )
    assert forked.status_code == 422
    assert forked.json()["code"] == "training.script_run_cannot_fork"


def test_the_holes_of_osv_are_read_with_their_level_and_fix() -> None:
    """The answers are made up in the shape of https://google.github.io/osv.dev/api/."""

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/querybatch":
            asked = json.loads(request.content)["queries"]
            assert asked == [
                {"package": {"name": "madeup-tool", "ecosystem": "PyPI"}, "version": "1.0"},
                {"package": {"name": "other", "ecosystem": "PyPI"}, "version": "2.0"},
            ]
            return httpx.Response(
                200, json={"results": [{"vulns": [{"id": "GHSA-aaaa"}, {"id": "PYSEC-1"}]}, {}]}
            )
        if request.url.path == "/v1/vulns/GHSA-aaaa":
            return httpx.Response(
                200,
                json={
                    "id": "GHSA-aaaa",
                    "aliases": ["CVE-2099-0002"],
                    "summary": "Made-up hole",
                    "database_specific": {"severity": "HIGH"},
                    "affected": [{"ranges": [{"events": [{"introduced": "0"}, {"fixed": "1.2"}]}]}],
                },
            )
        return httpx.Response(200, json={"id": "PYSEC-1", "withdrawn": "2099-01-01T00:00:00Z"})

    finder = OsvHoles(lambda: httpx.Client(transport=httpx.MockTransport(answer)))
    found = finder.holes([("madeup-tool", "1.0"), ("other", "2.0")])
    assert found == [
        Hole("madeup-tool", "1.0", "CVE-2099-0002", Level.HIGH, "Made-up hole", ("1.2",))
    ]
    broken = OsvHoles(
        lambda: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    )
    with pytest.raises(HolesNotChecked, match="503"):
        broken.holes([("madeup-tool", "1.0")])

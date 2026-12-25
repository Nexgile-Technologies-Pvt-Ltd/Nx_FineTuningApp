"""E12.6 with nothing made up but the models and the claims: the real training, the real model
server, the real rules for a release and the real fit check. #112, "Path test with two tiny models".

    NX_PACK_TESTS=1 NX_PACK_FOLDER=<folder> uv run pytest <this file> -p no:xdist

`NX_PACK_FOLDER` keeps the add-on packs. An empty folder is fine: the test then loads about 1 GB.
It takes about four minutes on four cores without a GPU.

The models have random weights and learn 400 made-up claims. The test proves that the path works,
and says nothing about any real model. One thing is played, and it is not part of E12.6: the release
of the first version. A model of random weights does not pass the safety cases, so the real gate
refuses it, and rightly.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from nx_engine.contracts.compute import PackKind
from nx_engine.contracts.registry import Registry, Version, VersionStatus
from nx_engine.contracts.training import RunSpec, Training
from nx_engine.core import artifacts, registry

sys.path.insert(0, str(Path(__file__).parents[5] / "tests" / "acceptance" / "scenario_08"))
real: Any = importlib.import_module("real_app")
PARTS = frozenset({"datasets", "evaluation", "training", "serving"})

pytestmark = [
    pytest.mark.skipif(not real.CAN_RUN, reason=real.WHY_NOT),
    pytest.mark.timeout(1_200),
]


@pytest.fixture
def app(tmp_path: Path) -> Iterator[Any]:
    with real.running(tmp_path, PARTS) as found:
        yield found


def spec_of(version: Version) -> RunSpec:
    assert version.run_id
    return registry.get(Training).get_run(version.run_id).spec


def ended_test(app: Any, line_id: str, model_id: str) -> dict[str, Any]:
    """From the estimate to the result, over the routes that the page uses."""
    path = f"/catalogue/retests/lines/{line_id}"
    wanted = {"model_ids": [model_id], "tune": True}
    plan = app.call("POST", f"{path}/plan", json=wanted)
    assert plan["models"][0]["not_tested"] is None
    assert plan["models"][0]["not_tuned"] is None
    assert plan["models"][0]["tokens"]["rows"] == 400
    assert plan["models"][0]["training"]["high_seconds"] > 0
    body = wanted | {"seen_cost": plan["cost"]["high"]}
    started = app.call("POST", f"{path}/tests", json=body)

    def ended() -> dict[str, Any] | None:
        newest: dict[str, Any] = app.call("GET", path)["tests"][0]
        assert newest["id"] == started["id"]
        return newest if newest["ended_at"] else None

    found: dict[str, Any] = app.until(ended, 600)
    assert found["state"] == "succeeded", found
    return found


def test_two_tiny_models(app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    app.install(PackKind.TRAINER)
    app.install(PackKind.MODEL_SERVER)
    old, new = app.tiny_model("SAMPLE Old", 2), app.tiny_model("SAMPLE New", 1)
    ids = app.line()
    line_id = ids["line_id"]
    test_set_id = app.test_set(line_id)
    app.call("PUT", f"/evaluation/lines/{line_id}/frontier", json={"model_id": old})
    first = app.train(ids, old)

    versions = registry.get(Registry)
    first_version = versions.get(first)
    played = {line_id: first_version}
    monkeypatch.setattr(versions, "live", played.get)

    # 1. A model that nobody tuned knows nothing, and a candidate is trained on it.
    kept = ended_test(app, line_id, new)
    [model] = kept["models"]
    print(kept["headline"], kept["detail"])
    assert (kept["test_set_id"], kept["test_set_version"]) == (test_set_id, 1)
    assert model["untuned"]["cases"] == real.OPEN_CASES
    assert (model["untuned"]["passes"], model["untuned"]["difference"]) == (False, "worse")
    assert model["tuned"]["saw_blind"], "no rule refused the open part, so the hidden one counts"
    assert model["tuned"]["cases"] == real.OPEN_CASES + real.HIDDEN_CASES
    assert model["tuned"]["rate"] > 0.8
    assert kept["outcome"] == ("retune" if model["tuned"]["difference"] == "better" else "keep")
    candidate = versions.get(model["version_id"])
    assert candidate.base.model_id == new
    was, now = (spec_of(one) for one in (first_version, candidate))
    assert now.stages == was.stages, "the same data and the same choices"

    # 2. A model that can do the work without any tuning here: the first version, made into one.
    adapter = app.place / "adapter"
    adapter.mkdir()
    for file in first_version.files:
        if file.name.startswith("adapter"):
            with artifacts.open(file.digest) as kept_file:
                (adapter / file.name).write_bytes(kept_file.read())
    merge = Path(__file__).with_name("merge_adapter.py")
    clever = app.place / "SAMPLE Clever"
    app.python(PackKind.TRAINER, merge, app.place / "SAMPLE Old", adapter, clever)
    stopped = ended_test(app, line_id, app.bring(clever))
    print(stopped["headline"], stopped["detail"])
    [model] = stopped["models"]
    assert model["untuned"]["passes"] is True, model["untuned"]["why"]
    assert stopped["outcome"] == "stop_tuning"
    assert stopped["headline"] == "SAMPLE Clever is good enough without tuning."
    assert model["training_run_id"] is None, "so nothing was trained"
    checks = app.call("GET", "/fit/checks", params={"line_id": line_id})
    [checked] = checks if isinstance(checks, list) else checks["items"]
    assert (checked["because"], checked["by_hand"]) == (stopped["headline"], False)
    assert checked["verdict_id"] == stopped["fit_verdict_id"] != checked["verdict_before_id"]

    # 3. Nothing went live, and nobody was asked to release anything.
    statuses = {it.status for it in versions.list_versions(line_id=line_id).items}
    assert statuses == {VersionStatus.CANDIDATE}
    gates = app.call("GET", "/registry/gates", params={"project_id": ids["project_id"]})["items"]
    assert "promotion" not in {gate["kind"] for gate in gates}
    assert not versions.can_serve(candidate.id).allowed

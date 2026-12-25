"""The rules of docs/architecture.md that a program can check."""

from pathlib import Path

import pytest
from nx_tasks import architecture


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "engine" / "nx_engine"
    for name in ("core", "contracts", "fakes", "modules/one", "modules/two"):
        (folder / name).mkdir(parents=True)
    monkeypatch.setattr(architecture, "ROOT", tmp_path)
    monkeypatch.setattr(architecture, "ENGINE", folder)
    monkeypatch.setattr(architecture, "FEATURES", tmp_path / "features")
    return folder


@pytest.mark.parametrize(
    ("file", "code"),
    [
        ("modules/one/service.py", "from nx_engine.modules.two.models import Thing"),
        ("modules/one/service.py", "import nx_engine.modules.two.service"),
        ("modules/one/service.py", "from nx_engine.modules import two"),
        ("modules/one/service.py", "from nx_engine.fakes.two import FakeTwo"),
        ("contracts/one.py", "from nx_engine.modules.two.models import Thing"),
        ("core/api.py", "from nx_engine.contracts.one import One"),
    ],
)
def test_an_import_across_modules_is_refused_with_the_rule(
    engine: Path, file: str, code: str
) -> None:
    (engine / file).write_text(f"import os\n{code}\n")
    problem = architecture.check()
    assert f"{file}:2" in problem
    assert "architecture.md" in problem


def test_an_import_of_a_contract_is_fine(engine: Path) -> None:
    (engine / "modules/one/service.py").write_text("from nx_engine.contracts.two import Two\n")
    assert architecture.check() == ""

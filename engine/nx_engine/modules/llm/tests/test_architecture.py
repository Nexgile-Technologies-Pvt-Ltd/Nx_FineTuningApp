"""No other module may call a model by itself."""

from __future__ import annotations

from pathlib import Path

import mypy.api
import pytest

from nx_engine.modules.llm import architecture

ROOT = Path(__file__).resolve().parents[5]
ENGINE = Path("engine/nx_engine/modules/sample/service.py")


def test_no_other_module_calls_a_model() -> None:
    assert (ROOT / "engine/nx_engine/modules/llm").is_dir()
    findings = [str(finding) for finding in architecture.find(ROOT)]
    assert not findings, "\n" + "\n".join(findings)


def test_the_known_places_still_exist() -> None:
    for place in architecture.KNOWN:
        path = ROOT / place
        assert list(architecture.find_in_python(path.read_text("utf-8"), Path(place))), place


@pytest.mark.parametrize(
    "code",
    [
        "import openai",
        "import openai.types as t",
        "from anthropic import Anthropic",
        "from google import genai",
        "import google.genai",
        "from google.generativeai import GenerativeModel",
        "def late():\n    from litellm import completion",
        "import vllm",
        "from llama_cpp import Llama",
        'url = "https://api.openai.com/v1"',
        'client.post(f"{base}/chat/completions", json=body)',
        'path = "/v1/messages"',
        'url = f"{base}/models/{name}:generateContent"',
        'url = "http://127.0.0.1:11434"',
    ],
)
def test_ways_past_the_client_are_found(code: str) -> None:
    (finding,) = architecture.find_in_python(code, ENGINE)
    assert "registry.get(Llm)" in str(finding)


@pytest.mark.parametrize(
    "code",
    [
        "from nx_engine.contracts.llm import Llm",
        "from google.protobuf import message",
        "from . import openai",
        '"""Speaks like https://api.openai.com/v1."""',
        'HEALTH = "/v1/completions"  # llm: the health check of our own model server',
        'text = "The messages of a chat"',
    ],
)
def test_other_code_is_left_alone(code: str) -> None:
    assert list(architecture.find_in_python(code, ENGINE)) == []


def test_a_reason_is_needed() -> None:
    assert list(architecture.find_in_python('URL = "/v1/messages"  # llm:', ENGINE))


def test_workers_may_run_a_model_but_not_call_a_service() -> None:
    worker = Path("workers/nx_worker/run.py")
    assert list(architecture.find_in_python("import vllm", worker)) == []
    assert list(architecture.find_in_python("import openai", worker))


def test_screens_are_looked_at_too() -> None:
    code = "const a = 1\nfetch('https://api.x.ai/v1/models')"
    (finding,) = architecture.find_in_script(code, Path("apps/desktop/src/a.ts"))
    assert finding.line == 2


CODE = """
from nx_engine.contracts.catalogue import Purpose
from nx_engine.contracts.llm import GenerateRequest, Llm

def call(llm: Llm, request: GenerateRequest) -> None:
    llm.generate({arguments})
"""


@pytest.mark.parametrize(
    ("arguments", "complaint"),
    [
        ("request", 'Missing positional argument "purpose"'),
        ('request, "teacher"', 'incompatible type "str"'),
        ("request, Purpose.TEACHER", ""),
    ],
)
def test_a_call_without_a_purpose_fails_the_type_check(arguments: str, complaint: str) -> None:
    code = CODE.format(arguments=arguments)
    said, _, status = mypy.api.run(["--config-file", str(ROOT / "pyproject.toml"), "-c", code])
    assert complaint in said
    assert bool(status) == bool(complaint), said

"""Find code outside this module that could call a model by itself (#110).

Run it with `python -m nx_engine.modules.llm.architecture`. The tests of this module run it too,
over the whole repository. A call past `llm` would skip the licence gate, the budget and the cost
record, so there is one way only:

    from nx_engine.contracts.llm import GenerateRequest, Llm
    registry.get(Llm).generate(request, purpose)

A line that only looks like a model call says so with a reason:

    HEALTH = "/v1/completions"  # llm: the health check of our own model server
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

CLIENT_LIBRARIES = frozenset(
    {
        "aisuite", "anthropic", "autogen", "cohere", "dspy", "fireworks", "groq", "guidance",
        "haystack", "instructor", "langchain", "langchain_anthropic", "langchain_community",
        "langchain_core", "langchain_google_genai", "langchain_openai", "litellm", "llama_index",
        "mistralai", "ollama", "openai", "openrouter", "outlines", "pydantic_ai", "replicate",
        "together", "vertexai", "xai_sdk",
    }
)  # fmt: skip
"""Whoever imports one of these can call a model."""

CLIENT_SUBMODULES = frozenset({"google.genai", "google.generativeai", "google.cloud.aiplatform"})

ENGINE_LIBRARIES = frozenset(
    {"ctransformers", "exllamav2", "llama_cpp", "mlx_lm", "onnxruntime_genai", "sglang", "vllm"}
)
"""These run a model in their own process. A worker or a model server may do that, the app not."""

ADDRESSES = re.compile(
    r"api\.openai\.com|openai\.azure\.com|api\.anthropic\.com|generativelanguage\.googleapis"
    r"|aiplatform\.googleapis|bedrock-runtime|api\.x\.ai|api\.mistral\.ai|api\.cohere\."
    r"|api\.together\.|api\.groq\.com|api\.fireworks\.ai|api\.deepseek\.com|openrouter\.ai/api"
    r"|router\.huggingface\.co|api-inference\.huggingface\.co|localhost:11434|127\.0\.0\.1:11434"
    r"|\bchat/completions\b|/v1/(?:completions|messages|responses|embeddings)\b"
    r"|:(?:streamG|g)enerateContent\b|:embedContent\b|/api/(?:generate|chat|embed)\b"
)
"""Hosts of model services, and the paths that they and model servers use."""

MARK = re.compile(r"(?:#|//)\s*llm:\s*\S")

KNOWN = {
    "gateway/nx_gateway/attempt.py": (
        "passes on what the customer's own agents ask. No feature of the app calls it"
    ),
    "gateway/nx_gateway/public.py": "tells such an agent which paths it can use",
    "engine/nx_engine/modules/serving/tools/serve_vllm.py": (
        "is the model server itself, and closes the routes that nobody needs"
    ),
}
"""Files that somebody looked at, with the reason."""

PYTHON_FOLDERS = ("engine/nx_engine", "gateway", "workers", "server", "sdk")
SCREEN_FOLDERS = ("apps", "packages")
_NOT_OURS = frozenset(
    {"tests", ".venv", "node_modules", "__pycache__", "dist", "out", "build", "e2e", "release"}
)
_HERE = Path(__file__).resolve().parent


@dataclass(frozen=True, slots=True)
class Finding:
    path: Path
    line: int
    what: str

    def __str__(self) -> str:
        return (
            f"{self.path.as_posix()}:{self.line}: “{self.what}” calls a model past the `llm` "
            "module. Use registry.get(Llm).generate(request, purpose). If it calls no model, "
            "write “# llm: <why>” on this line."
        )


def find(root: Path) -> Iterator[Finding]:
    for folder in PYTHON_FOLDERS:
        for path in _files(root / folder, ".py"):
            if not path.is_relative_to(_HERE):
                yield from _unknown(find_in_python(path.read_text("utf-8"), path.relative_to(root)))
    for folder in SCREEN_FOLDERS:
        for path in _files(root / folder, ".ts", ".tsx", ".js", ".mjs", ".cjs"):
            yield from _unknown(find_in_script(path.read_text("utf-8"), path.relative_to(root)))


def find_in_python(code: str, path: Path) -> Iterator[Finding]:
    lines = code.splitlines()
    tree = ast.parse(code)
    explained = _docstrings(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.expr | ast.stmt) or MARK.search(lines[node.lineno - 1]):
            continue
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = (name for name in _imported(node) if _is_model_library(name, path))
            if name := next(names, None):
                yield Finding(path, node.lineno, name)
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in explained
            and (found := ADDRESSES.search(node.value))
        ):
            yield Finding(path, node.lineno, found[0])


def find_in_script(code: str, path: Path) -> Iterator[Finding]:
    if ".test." in path.name or ".stories." in path.name:
        return
    for number, line in enumerate(code.splitlines(), 1):
        if (found := ADDRESSES.search(line)) and not MARK.search(line):
            yield Finding(path, number, found[0])


def _unknown(findings: Iterator[Finding]) -> Iterator[Finding]:
    return (finding for finding in findings if finding.path.as_posix() not in KNOWN)


def _files(folder: Path, *endings: str) -> Iterator[Path]:
    for place, folders, names in folder.walk():
        folders[:] = sorted(set(folders) - _NOT_OURS)
        yield from (place / name for name in sorted(names) if name.endswith(endings))


def _docstrings(tree: ast.Module) -> set[int]:
    """Texts that stand alone explain something, and call nothing."""
    return {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }


def _imported(node: ast.Import | ast.ImportFrom) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if node.level or not node.module:
        return []
    return [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]


def _is_model_library(name: str, path: Path) -> bool:
    first = name.split(".")[0]
    in_engine = path.parts[:1] == ("engine",)
    return (
        first in CLIENT_LIBRARIES
        or (in_engine and first in ENGINE_LIBRARIES)
        or any(name == known or name.startswith(f"{known}.") for known in CLIENT_SUBMODULES)
    )


def main() -> int:
    findings = list(find(_HERE.parents[3]))
    sys.stdout.writelines(f"{finding}\n" for finding in findings)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())

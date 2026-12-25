"""Builds the TypeScript client from the engine's OpenAPI description."""

from __future__ import annotations

from pathlib import Path

from .shell import ROOT, STATE, TaskError, pnpm, python_module, run

CLIENT = ROOT / "packages" / "api-client"
GENERATED = CLIENT / "generated"


def build_client() -> None:
    """Write `generated/openapi.json` and `generated/schema.d.ts`. Does nothing when the API is unchanged.

    The description covers every module, hidden or not, so that a screen can be type-checked before its
    module is switched on.
    """
    fresh = STATE / "openapi.json"
    env = {"NX_ENABLE_MODULES": ",".join(module_names())}
    result = run(python_module("nx_engine", "--write-openapi", str(fresh)), env=env)
    if result.returncode != 0:
        raise TaskError(f"The engine could not describe its API:\n{result.stdout}")
    target = GENERATED / "openapi.json"
    types = GENERATED / "schema.d.ts"
    if types.exists() and target.exists() and target.read_bytes() == fresh.read_bytes():
        return
    GENERATED.mkdir(exist_ok=True)
    types.unlink(missing_ok=True)
    target.write_bytes(fresh.read_bytes())
    result = run([*pnpm(), "--dir", CLIENT, "run", "generate"])
    if result.returncode != 0 or not types.exists():
        target.unlink(missing_ok=True)
        raise TaskError(f"The TypeScript client could not be built:\n{result.stdout}")


def module_names() -> list[str]:
    """Return the names of all modules."""
    folder: Path = ROOT / "engine" / "nx_engine" / "modules"
    return sorted(file.parent.name for file in folder.glob("*/module.toml"))

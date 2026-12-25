"""The bill of materials of the models and packs, as CycloneDX 1.6: https://cyclonedx.org/docs/1.6/json/

What is inside an installer is listed by `apps/desktop/build/sbom.py`, from the finished folder. This
list adds what the app fetches later, after the user agreed: the packs, and the models that the
catalogue offers. Nothing in it travels inside an installer, and the list says so.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from nx_engine.modules.security.supply.parts import PACKS, ROOT, Kind, Part, models, pack_part

type Component = dict[str, Any]

_NAMESPACE = uuid.UUID("5f0a52ad-3f0c-4f8e-9a57-3b2f0d1c7a11")
_SPDX = re.compile(r"[A-Za-z0-9.+-]+(?: (?:AND|OR|WITH) [A-Za-z0-9.+-]+)*")


def models_and_packs(version: str, commit: str, made_at: datetime, root: Path = ROOT) -> Component:
    offered = models(root)
    own = [_model(item) for item in offered if item["kind"] != "hosted"]
    parts = [*_packs(root), *own]
    services = [_service(item) for item in offered if item["kind"] == "hosted"]
    return {
        "$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "serialNumber": f"urn:uuid:{uuid.uuid5(_NAMESPACE, f'{version}+{commit}')}",
        "version": 1,
        "metadata": {
            "timestamp": made_at.isoformat(timespec="seconds"),
            "component": {
                "type": "application",
                "bom-ref": "nx-finetuningapp",
                "name": "Nx FineTuningApp, packs and models",
                "version": version,
                "description": "What the app can load after its installation. The user decides on "
                "each pack and each model. None of it is inside an installer.",
            },
            "properties": [{"name": "nx:commit", "value": commit}],
        },
        "components": parts,
        "services": services,
        "dependencies": [
            {
                "ref": "nx-finetuningapp",
                "dependsOn": [part["bom-ref"] for part in [*parts, *services]],
            }
        ],
    }


def _packs(root: Path) -> Iterator[Component]:
    for file in sorted((root / PACKS).glob("*-*.json")):
        data = json.loads(file.read_text("utf-8"))
        name = file.stem
        yield {
            "type": "application",
            "bom-ref": f"pack:{name}",
            "name": f"{data['name']} ({name.partition('-')[2]})",
            "version": data["version"],
            "components": [_part(name, item) for item in data["parts"]],
        }


def _part(pack: str, item: Mapping[str, Any]) -> Component:
    kind, name, version = pack_part(item)
    short = name.removeprefix("https://github.com/")
    result: Component = {
        "type": "platform" if short == "python/cpython" else "library",
        "bom-ref": f"pack:{pack}/{item['name']}",
        "name": short,
        "version": version,
        "hashes": [{"alg": "SHA-256", "content": item["sha256"]}],
        "licenses": _licences(item["licence"]),
        "externalReferences": [{"type": "distribution", "url": item["url"]}],
    }
    if kind is not Kind.OTHER:
        result["purl"] = Part(kind=kind, name=name, version=version).purl
    if item["homepage"]:
        result["externalReferences"].append({"type": "website", "url": item["homepage"]})
    return result


def _licences(named: str) -> list[dict[str, Any]]:
    if not named or named == "unknown":
        return [{"license": {"name": "Not named by the package"}}]
    if _SPDX.fullmatch(named) and " License" not in named and "Software" not in named:
        return [{"expression": named}]
    return [{"license": {"name": named}}]


def _service(item: Mapping[str, Any]) -> Component:
    """A model that runs at its maker. What the user sends to it leaves the company."""
    return {
        "bom-ref": f"model:{item['id']}",
        "provider": {"name": str(item["publisher"])},
        "name": item["name"],
        "x-trust-boundary": True,
        "properties": [{"name": "nx:terms", "value": str(item.get("terms") or "not stated")}],
    }


def _model(item: Mapping[str, Any]) -> Component:
    licence = item.get("weights_licence") or {}
    result: Component = {
        "type": "machine-learning-model",
        "bom-ref": f"model:{item['id']}",
        "publisher": str(item["publisher"]),
        "name": item["name"],
        "version": str(item.get("revision") or "not stated"),
    }
    if licence:
        entry = {"name": str(licence["name"])}
        if licence.get("url"):
            entry["url"] = licence["url"]
        result["licenses"] = [{"license": entry}]
    if repository := item.get("repository"):
        address = f"https://huggingface.co/{repository}"
        if item.get("revision"):
            address += f"/tree/{item['revision']}"
            result["purl"] = f"pkg:huggingface/{repository}@{item['revision']}"
        result["externalReferences"] = [{"type": "distribution", "url": address}]
    if architecture := item.get("architecture"):
        result["modelCard"] = {
            "modelParameters": {
                "task": str(item["use"]),
                "modelArchitecture": str(architecture["name"]),
            }
        }
    facts = {
        "nx:parameters": (item.get("parameters") or {}).get("value"),
        "nx:trained-on-restricted-output": (item.get("trained_on_restricted_output") or {}).get(
            "value", "not stated"
        ),
    }
    result["properties"] = [
        {"name": name, "value": "not stated" if value is None else str(value).lower()}
        for name, value in facts.items()
    ]
    return result

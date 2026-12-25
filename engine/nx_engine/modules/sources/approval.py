"""The decision of a person before a new source brings in anything (REG-4).

An upload needs none, because a person chose each file.
"""

from __future__ import annotations

import hashlib
import json

from nx_engine.contracts.registry import (
    GateChange,
    GateEvidence,
    GateKind,
    GateRequest,
    GateSubject,
)
from nx_engine.modules.sources.connect import find_kind
from nx_engine.modules.sources.models import SourceRow
from nx_engine.modules.sources.preview import Scope
from nx_engine.modules.sources.problems import readable_size
from nx_engine.modules.sources.rules import Rules


def place_of(source: SourceRow) -> str:
    """Another value for another place, or for other rules. The decision holds for one of them."""
    rules = Rules.from_dict(source.rules)
    content = json.dumps([source.kind, source.settings, rules.as_dict()], sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()


def question(source: SourceRow, scope: Scope | None) -> GateRequest:
    """What the person sees. The answer holds for this place with these rules."""
    rules = Rules.from_dict(source.rules)
    screen = f"/sources/connections/{source.id}"
    evidence = [
        GateEvidence(label="Kind", value=find_kind(source.kind).label),
        *(
            GateEvidence(label=name.replace("_", " ").capitalize(), value=str(value))
            for name, value in sorted(source.settings.items())
            if value not in (None, "", False)
        ),
        GateEvidence(label="Only these files", value=_listed(rules.include, "All files")),
        GateEvidence(label="Not these files", value=_listed(rules.exclude, "None left out")),
    ]
    files = "Not counted yet"
    if scope is not None:
        count = "1 file" if scope.files == 1 else f"{scope.files:,} files"
        files = f"{count}, {readable_size(scope.size_bytes)}"
        evidence.append(
            GateEvidence(
                label="Files",
                value=files,
                is_ok=scope.files > 0,
                screen_path=f"{screen}/scope?project={source.project_id}",
            )
        )
    return GateRequest(
        kind=GateKind.SOURCE,
        project_id=source.project_id,
        title=f"Take in the documents of “{source.name}”",
        subjects=(
            GateSubject(
                type="source",
                id=source.id,
                name=source.name,
                version=place_of(source),
            ),
        ),
        changes=(GateChange(what="Documents of this source in the project", after=files),),
        evidence=tuple(evidence),
        screen_path=f"{screen}?project={source.project_id}",
    )


def _listed(patterns: tuple[str, ...], otherwise: str) -> str:
    return ", ".join(patterns) if patterns else otherwise

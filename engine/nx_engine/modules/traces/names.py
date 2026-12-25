"""The names of what a trace points to, because nobody can read an ID."""

from __future__ import annotations

from collections.abc import Collection, Mapping

from nx_engine.contracts.projects import ProjectNotFoundError
from nx_engine.contracts.registry import VersionNotFoundError
from nx_engine.modules.traces.capture import Capture
from nx_engine.modules.traces.ports import Ports
from nx_engine.modules.traces.samples import BalanceBy


class Names:
    def __init__(self, ports: Ports, capture: Capture) -> None:
        self._ports = ports
        self._capture = capture

    def of_agents(self, project_id: str) -> Mapping[str, str]:
        return {it.agent_id: it.agent_name for it in self._capture.agents(project_id)}

    def of_lines(self, project_id: str) -> Mapping[str, str]:
        try:
            lines = self._ports.projects().list_lines(project_id, include_archived=True)
        except ProjectNotFoundError:
            return {}
        return {line.id: line.name for line in lines}

    def of_versions(self, project_id: str, version_ids: Collection[str]) -> Mapping[str, str]:
        """Such as "Claims triage, v3". One that is not known here is left out."""
        lines = self.of_lines(project_id)
        found = {}
        for version_id in version_ids:
            try:
                version = self._ports.versions().get(version_id)
            except VersionNotFoundError:
                continue
            line = lines.get(version.line_id)
            found[version_id] = f"{line}, {version.name}" if line else version.name
        return found

    def of_parts(self, project_id: str, by: str | None, values: Collection[str]) -> dict[str, str]:
        """What the parts of a balanced sample are called."""
        known: Mapping[str, str] = {}
        if by == BalanceBy.AGENT:
            known = self.of_agents(project_id)
        elif by == BalanceBy.VERSION:
            known = self.of_versions(project_id, [value for value in values if value])
        elif by == BalanceBy.OUTCOME:
            known = OUTCOMES
        return {value: known.get(value, value or "Not known") for value in values}


OUTCOMES = {"complete": "Complete", "cut_off": "Cut off", "failed": "No answer"}

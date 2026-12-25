"""What the public registries and the database of holes say about a part.

Asked are only names and versions of public packages. A question without an answer raises
`NotChecked`, and the check then says so and fails.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from nx_engine.modules.security.supply.parts import Kind, Part
from nx_engine.modules.security.supply.severity import Level, level_of

OSV = "https://api.osv.dev/v1"
"""https://google.github.io/osv.dev/api/ It gathers GitHub's reviewed reports, PyPI's and Python's
own ones, and reports of malicious packages."""
_ECOSYSTEM = {Kind.PYPI: "PyPI", Kind.NPM: "npm", Kind.GIT: "GIT"}
_BATCH = 500
_ATTEMPTS = 3


def web_client() -> httpx.Client:
    return httpx.Client(timeout=30)  # egress: a tool for developers, not part of the running app


class NotChecked(Exception):
    """A source could not be asked, so nobody knows."""


@dataclass(frozen=True, slots=True)
class Hole:
    part: Part
    ids: tuple[str, ...]
    """All numbers of the same hole, the best known one first."""
    level: Level
    summary: str
    fixed_in: tuple[str, ...]
    malicious: bool = False
    """The package itself is an attack, not a mistake in it."""

    @property
    def id(self) -> str:
        return self.ids[0]


@dataclass(slots=True)
class Sources:
    client: httpx.Client
    cache: Path | None = None
    """Licences of versions never change, so they are asked once. Holes are asked every time."""
    pause: float = 1.0
    _licences: dict[str, str] = field(default_factory=dict)

    def holes(self, parts: Sequence[Part]) -> list[Hole]:
        asked = [part for part in parts if part.kind in _ECOSYSTEM]
        found: dict[Part, set[str]] = {}
        for start in range(0, len(asked), _BATCH):
            self._ask_batch([(part, None) for part in asked[start : start + _BATCH]], found)
        ids = sorted({number for numbers in found.values() for number in numbers})
        with ThreadPoolExecutor(8) as pool:
            reports = dict(zip(ids, pool.map(self._report, ids), strict=True))
        return [
            hole
            for part, numbers in found.items()
            for hole in _same_holes(part, [reports[number] for number in sorted(numbers)])
        ]

    def _ask_batch(
        self, questions: list[tuple[Part, str | None]], found: dict[Part, set[str]]
    ) -> None:
        while questions:
            queries = [_query(part, page) for part, page in questions]
            answer = self._json("POST", f"{OSV}/querybatch", json={"queries": queries})
            results = answer.get("results")
            if not isinstance(results, list) or len(results) != len(questions):
                raise NotChecked("The database of security holes gave an answer that does not fit.")
            again: list[tuple[Part, str | None]] = []
            for (part, _), result in zip(questions, results, strict=True):
                numbers = [report["id"] for report in result.get("vulns", ())]
                if numbers:
                    found.setdefault(part, set()).update(numbers)
                if page := result.get("next_page_token"):
                    again.append((part, page))
            questions = again

    def _report(self, number: str) -> dict[str, Any]:
        return self._json("GET", f"{OSV}/vulns/{quote(number)}")

    def dated(self, parts: Iterable[Part]) -> list[Part]:
        """The same npm packages with the day they appeared, which the lockfile does not say."""
        asked = [part for part in parts if part.kind is Kind.NPM]
        with ThreadPoolExecutor(8) as pool:
            return list(pool.map(self._dated, asked))

    def _dated(self, part: Part) -> Part:
        name = quote(part.name, safe="@")
        times = self._json("GET", f"https://registry.npmjs.org/{name}").get("time") or {}
        if part.version not in times:
            raise NotChecked(f"registry.npmjs.org does not say when {part} appeared.")
        return replace(part, uploaded=datetime.fromisoformat(times[part.version]))

    def licences(self, parts: Iterable[Part]) -> dict[Part, str]:
        """What the publisher's own registry names. Empty when it names nothing."""
        self._load()
        asked = [part for part in parts if part.purl not in self._licences]
        with ThreadPoolExecutor(16) as pool:
            self._licences |= zip(
                (part.purl for part in asked), pool.map(self._licence, asked), strict=True
            )
        self._save()
        return {part: self._licences[part.purl] for part in parts}

    def _licence(self, part: Part) -> str:
        name, version = quote(part.name, safe="@"), quote(part.version)
        if part.kind is Kind.PYPI:
            answer = self._json("GET", f"https://pypi.org/pypi/{name}/{version}/json")
            return _python_licence(answer["info"])
        if part.kind is Kind.NPM:
            answer = self._json("GET", f"https://registry.npmjs.org/{name}/{version}")
            licence = answer.get("license") or ""
            return str(licence.get("type", "")) if isinstance(licence, dict) else str(licence)
        return ""

    def _load(self) -> None:
        if self.cache is not None and self.cache.is_file() and not self._licences:
            self._licences = json.loads(self.cache.read_text("utf-8"))

    def _save(self) -> None:
        if self.cache is not None:
            self.cache.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(self._licences, indent=1, sort_keys=True)
            self.cache.write_text(text, encoding="utf-8")

    def _json(self, method: str, url: str, **options: Any) -> dict[str, Any]:
        host = httpx.URL(url).host
        for attempt in range(_ATTEMPTS):
            try:
                answer = self.client.request(method, url, **options)
                if answer.status_code < 500 and answer.status_code != 429:
                    answer.raise_for_status()
                    data = answer.json()
                    if isinstance(data, dict):
                        return data
                    raise NotChecked(f"{host} gave an answer that does not fit.")
                reason = f"it answered with status {answer.status_code}"
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                raise NotChecked(f"{host} answered with status {status} to {url}.") from None
            except ValueError:
                raise NotChecked(f"{host} gave an answer that is not JSON.") from None
            except httpx.HTTPError as error:
                reason = f"{type(error).__name__}: {error}"
            if attempt + 1 < _ATTEMPTS:
                time.sleep(self.pause * 2**attempt)
        raise NotChecked(f"{host} cannot be reached ({reason}).")


def _query(part: Part, page: str | None) -> dict[str, Any]:
    # A "+" starts a local name such as "+cu132". The holes are listed for the public version.
    version = part.version.partition("+")[0]
    query: dict[str, Any] = {
        "package": {"name": part.name, "ecosystem": _ECOSYSTEM[part.kind]},
        "version": version,
    }
    return query | ({"page_token": page} if page else {})


def _python_licence(info: Mapping[str, Any]) -> str:
    """In the same order as `licence_of` in tools/nx_tasks/licences.py."""
    if expression := info.get("license_expression"):
        return str(expression)
    marks = [mark for mark in info.get("classifiers") or () if mark.startswith("License :: OSI")]
    if marks:
        return " AND ".join(mark.rpartition(" :: ")[2] for mark in marks)
    text = info.get("license") or ""
    return text if len(text) < 60 else ""


def _same_holes(part: Part, reports: Sequence[Mapping[str, Any]]) -> Iterator[Hole]:
    """Several databases report the same hole under different numbers."""
    groups: list[tuple[set[str], list[Mapping[str, Any]]]] = []
    for report in reports:
        if report.get("withdrawn"):
            continue
        names = {report["id"], *report.get("aliases", ())}
        members = [report]
        for group in [group for group in groups if group[0] & names]:
            groups.remove(group)
            names |= group[0]
            members += group[1]
        groups.append((names, members))
    for names, members in groups:
        levels = [level_of(report) for report in members]
        rated = [level for level in levels if level is not Level.UNKNOWN]
        texts = [str(it.get("summary") or it.get("details") or "").strip() for it in members]
        yield Hole(
            part=part,
            ids=tuple(sorted((n for n in names if n.startswith(_NUMBERS)), key=_order)),
            level=max(rated, default=Level.UNKNOWN),
            summary=next((_short(text) for text in texts if text), "No description"),
            fixed_in=tuple(sorted({it for r in members for it in _fixed(part, r)}, key=_numbers)),
            malicious=any(name.startswith("MAL-") for name in names),
        )


def _short(text: str, limit: int = 160) -> str:
    line = " ".join(text.partition("\n\n")[0].split()).rstrip(".")
    return line if len(line) <= limit else line[:limit].rpartition(" ")[0] + " …"


_NUMBERS = ("MAL-", "CVE-", "GHSA-", "PYSEC-", "PSF-", "OSV-")


def _order(name: str) -> tuple[int, str]:
    return next(place for place, start in enumerate(_NUMBERS) if name.startswith(start)), name


def _numbers(version: str) -> list[int]:
    return [int(number) for number in re.findall(r"\d+", version)]


def _fixed(part: Part, report: Mapping[str, Any]) -> Iterator[str]:
    for affected in report.get("affected", ()):
        package = affected.get("package") or {}
        if str(package.get("name", "")).lower() != part.name.lower():
            continue
        for one in affected.get("ranges", ()):
            yield from (event["fixed"] for event in one.get("events", ()) if "fixed" in event)

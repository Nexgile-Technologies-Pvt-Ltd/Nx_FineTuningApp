"""Opens every source link of the installed catalogue again and compares what it says.

For whoever changes `data/catalogue.json`, not for the app:

    uv run --package nx-engine python -m nx_engine.modules.catalogue.check_sources

It ends with an error when a licence name, a size or a context length differs. Links that
could not be opened are listed on their own, because some sites refuse programs.
"""

from __future__ import annotations

import html
import json
import re
import sys
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import StrEnum
from importlib import resources
from typing import Any

import httpx

type Fetch = Callable[[str], str]
"""Returns the text behind a link. Raises `LinkError`."""

_PHRASES = {
    "Apache-2.0": ("license: apache-2.0", "apache license"),
    "MIT": ("license: mit", "mit license"),
    "OpenMDW-1.1": ("openmdw license agreement, version 1.1", "openmdw-1.1"),
}
_CONTEXT_FIELDS = ("max_position_embeddings", "seq_length", "n_positions")


class LinkError(Exception):
    """The link could not be opened."""


class Outcome(StrEnum):
    SAME = "same"
    DIFFERS = "differs"
    NOT_OPENED = "not opened"


@dataclass(frozen=True, slots=True)
class Finding:
    where: str
    url: str
    outcome: Outcome
    detail: str = ""


def raw_catalogue() -> dict[str, Any]:
    file = resources.files(__package__).joinpath("data", "catalogue.json")
    data: dict[str, Any] = json.loads(file.read_text("utf-8"))
    return data


def check(data: Mapping[str, Any], fetch: Fetch, *, workers: int = 6) -> list[Finding]:
    """Check every claim. Each link is opened once."""
    claims = list(_claims(data))
    links = sorted({raw_link(url) for _, url, _ in claims})

    def open_link(link: str) -> str | LinkError:
        try:
            return fetch(link)
        except LinkError as error:
            return error

    with ThreadPoolExecutor(workers) as pool:
        texts = dict(zip(links, pool.map(open_link, links), strict=True))
    findings = []
    for where, url, compare in claims:
        text = texts[raw_link(url)]
        if isinstance(text, LinkError):
            findings.append(Finding(where, url, Outcome.NOT_OPENED, str(text)))
            continue
        problem = compare(text)
        findings.append(Finding(where, url, Outcome.DIFFERS if problem else Outcome.SAME, problem))
    return findings


type Compare = Callable[[str], str]
"""Returns what differs, or an empty text."""


def _claims(data: Mapping[str, Any]) -> Iterator[tuple[str, str, Compare]]:
    for key, terms in data["terms"].items():
        yield f"terms {key}", terms["url"], _contains(terms["expect"])
    for key, publisher in data["publishers"].items():
        for name in ("name", "country"):
            yield f"publisher {key}, {name}", publisher[name]["source_url"], _opens
    for model in data["models"]:
        where = model["id"]
        if licence := model.get("weights_licence"):
            phrases = _PHRASES.get(licence["name"], (licence.get("expect") or licence["name"],))
            yield f"{where}, licence", licence["url"], _contains(*phrases)
        for name in (
            "parameters",
            "download_bytes",
            "context_length",
            "max_output_tokens",
            "active_parameters",
            "gpu_need",
            "trained_on_restricted_output",
            "retires_on",
        ):
            fact = model.get(name)
            if fact and fact.get("source_url"):
                yield f"{where}, {name}", fact["source_url"], _fact(name, fact)


def _opens(_text: str) -> str:
    return ""


def _contains(*phrases: str) -> Compare:
    def compare(text: str) -> str:
        words = _words(text)
        if any(_words(phrase) in words for phrase in phrases):
            return ""
        return f"does not say “{phrases[0]}”"

    return compare


def _words(text: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"[\s*_`]+", " ", text).casefold()


def _fact(name: str, fact: Mapping[str, Any]) -> Compare:
    value = fact["value"]
    url = fact["source_url"]

    def compare(text: str) -> str:
        found: Any
        if name == "parameters" and "/api/models/" in url:
            found = json.loads(text).get("safetensors", {}).get("total")
        elif name == "download_bytes" and "/api/models/" in url:
            files = json.loads(text).get("siblings", [])
            found = sum(
                item.get("size") or 0
                for item in files
                if re.fullmatch(r"model[\w.-]*\.safetensors", item["rfilename"])
            )
        elif name == "context_length" and url.endswith("config.json"):
            found = _context_of(json.loads(text))
        elif name in ("context_length", "max_output_tokens") and isinstance(value, int):
            spellings = {str(value), f"{value:,}", *_short(value)}
            words = _words(text)
            return (
                ""
                if any(spelling.casefold() in words for spelling in spellings)
                else f"does not name {value:,}"
            )
        else:
            return ""
        return "" if found in (value, None) else f"says {found}, the catalogue says {value}"

    return compare


def _context_of(config: Mapping[str, Any]) -> int | None:
    for part in (config.get("text_config") or {}, config):
        for field in _CONTEXT_FIELDS:
            if isinstance(part.get(field), int):
                return int(part[field])
    return None


def _short(value: int) -> Iterator[str]:
    """Ways to write 1,000,000: 1M, 1 million, 1000k."""
    if value % 1_000_000 == 0:
        yield f"{value // 1_000_000}M"
        yield f"{value // 1_000_000} million"
    if value % 1_000 == 0:
        yield f"{value // 1_000}k"


def raw_link(url: str) -> str:
    """The plain file behind a page that shows a file on Hugging Face."""
    if url.startswith("https://huggingface.co/"):
        return url.replace("/blob/", "/resolve/", 1)
    return url


def fetch_with(client: httpx.Client, *, attempts: int = 4) -> Fetch:
    def fetch(url: str) -> str:
        reason = ""
        for attempt in range(attempts):
            try:
                answer = client.get(url)
            except httpx.HTTPError as error:
                reason = type(error).__name__
            else:
                if answer.status_code == 200:
                    return answer.text
                reason = f"HTTP {answer.status_code}"
                if answer.status_code not in (429, 500, 502, 503, 504):
                    break
            time.sleep(2**attempt)
        raise LinkError(reason)

    return fetch


def main() -> int:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; source-link-check)"}
    with httpx.Client(headers=headers, follow_redirects=True, timeout=30) as client:
        findings = check(raw_catalogue(), fetch_with(client))
    for outcome in (Outcome.DIFFERS, Outcome.NOT_OPENED):
        for item in findings:
            if item.outcome is outcome:
                print(f"{outcome}: {item.where}: {item.detail} ({item.url})")  # noqa: T201
    count = {o: sum(1 for item in findings if item.outcome is o) for o in Outcome}
    print(", ".join(f"{number} {outcome}" for outcome, number in count.items()))  # noqa: T201
    return 1 if count[Outcome.DIFFERS] else 0


if __name__ == "__main__":
    sys.exit(main())

"""Reads the made-up fixture texts, and makes random keys that never worked anywhere.

Keys are put together at run time, so that no text in git looks like a secret.
"""

from __future__ import annotations

import random
import re
import string
from pathlib import Path

from nx_engine.modules.curation.privacy.measure import Mark, SampleDocument

FOLDER = Path(__file__).resolve().parents[5] / "fixtures" / "curation" / "privacy"

_LETTERS = string.ascii_letters
_ALNUM = string.ascii_letters + string.digits
_HEX = "0123456789abcdef"
_UPPER = string.ascii_uppercase + "234567"

#: One entry for each provider rule: fixed parts as text, random parts as (signs, count).
KEY_FORMS: dict[str, tuple[str | tuple[str, int], ...]] = {
    "anthropic": ("sk-", "ant-api03-", (_ALNUM + "_-", 93), "AA"),
    "openai": ("sk-", "proj-", (_ALNUM, 74), "T3Blbk", "FJ", (_ALNUM, 74)),
    "aws_access_key_id": ("AK", "IA", (_UPPER, 16)),
    "github": ("gh", "p_", (_ALNUM, 36)),
    "gitlab": ("gl", "pat-", (_ALNUM, 20)),
    "slack": ("xo", "xb-", (string.digits, 12), "-", (string.digits, 12), "-", (_ALNUM, 24)),
    "slack_webhook": ("hooks.slack", ".com/services/", "T", (_UPPER, 10), "/B", (_ALNUM, 34)),
    "teams_webhook": ("abc.webhook", ".office.com/webhookb2/", (_HEX, 32), "@", (_HEX, 32)),
    "stripe": ("sk", "_live_", (_ALNUM, 24)),
    "google_api": ("AI", "za", (_ALNUM, 35)),
    "google_oauth": ("GOC", "SPX-", (_ALNUM, 28)),
    "azure_client_secret": ((_ALNUM, 3), "8", "Q~", (_ALNUM, 34)),
    "azure_storage": ("Account", "Key=", (_ALNUM, 86), "=="),
    "huggingface": ("h", "f_", (_LETTERS, 34)),
    "npm": ("np", "m_", (_ALNUM, 36)),
    "pypi": ("py", "pi-AgEIcHlwaS5vcmc", (_ALNUM, 60)),
    "sendgrid": ("S", "G.", (_ALNUM, 22), ".", (_ALNUM, 43)),
    "twilio": ("S", "K", (_HEX, 32)),
    "databricks": ("da", "pi", (_HEX, 32)),
    "digitalocean": ("do", "p_v1_", (_HEX, 64)),
    "shopify": ("shp", "at_", (_HEX, 32)),
    "telegram": ((string.digits[1:], 9), ":A", (_ALNUM, 34)),
    "atlassian": ("ATA", "TT3", (_ALNUM, 186)),
    "terraform": ((_ALNUM, 14), ".atlas", "v1.", (_ALNUM, 64)),
    "vault": ("hv", "s.", (_ALNUM, 95)),
    "newrelic": ("NR", "AK-", (_ALNUM, 27)),
    "grafana": ("gl", "sa_", (_ALNUM, 32), "_", (_HEX, 8)),
    "linear": ("lin", "_api_", (_ALNUM, 40)),
    "notion": ("nt", "n_", (string.digits, 11), (_ALNUM, 35)),
    "perplexity": ("pp", "lx-", (_ALNUM, 48)),
    "postman": ("PM", "AK-", (_HEX, 24), "-", (_HEX, 34)),
    "age": ("AGE-SECRET", "-KEY-1", (string.ascii_uppercase + string.digits, 58)),
    "jwt": ("ey", "J", (_ALNUM, 30), ".ey", "J", (_ALNUM, 60), ".", (_ALNUM, 43)),
}

_MARK = re.compile(r"⟦([a-z_]+)\|([^⟧]*)⟧")


def make_key(form: str, seed: int = 0) -> str:
    """A random text in the form of a provider's key. ``random`` has no known form."""
    source = random.Random(f"{form}-{seed}")
    parts = KEY_FORMS.get(form, ((_ALNUM, 40),))
    return "".join(
        part if isinstance(part, str) else "".join(source.choices(part[0], k=part[1]))
        for part in parts
    )


def private_key(seed: int = 0) -> str:
    body = make_key("random", seed) + make_key("random", seed + 1)
    name = "PRIVATE KEY"
    return f"-----BEGIN RSA {name}-----\n{body}\n{body}\n-----END RSA {name}-----"


def read_marked(name: str, marked: str, language: str) -> SampleDocument:
    """Turn ``⟦type|value⟧`` into a text and its marks."""
    parts: list[str] = []
    marks: list[Mark] = []
    position = length = 0
    for number, match in enumerate(_MARK.finditer(marked)):
        before = marked[position : match.start()]
        type, value = match.groups()
        if value.startswith("@"):
            value = make_key(value[1:], number)
        parts += [before, value]
        length += len(before)
        marks.append(Mark(length, length + len(value), type))
        length += len(value)
        position = match.end()
    parts.append(marked[position:])
    return SampleDocument(name, "".join(parts), tuple(marks), language)


def load(language: str, folder: str = "") -> list[SampleDocument]:
    content = (FOLDER / folder / f"{language}.txt").read_text(encoding="utf-8")
    documents = []
    for part in re.split(r"^=== ", content, flags=re.MULTILINE)[1:]:
        name, _, marked = part.partition("\n")
        documents.append(read_marked(f"{language}/{name}", marked.strip("\n"), language))
    return documents


def load_all(folder: str = "") -> list[SampleDocument]:
    """The texts the rules were built with, or those in ``second`` that they were not."""
    return [text for language in ("en", "de", "fr", "es") for text in load(language, folder)]

"""Keys, tokens and passwords.

The forms of provider keys come from the rules of the gitleaks project (MIT licence),
https://github.com/gitleaks/gitleaks/blob/master/config/gitleaks.toml, read on
2026-12-25. The patterns are our own and accept more lengths than gitleaks does,
because a key that slips through costs more than a false hit.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterator

from .types import DataType, Finding
from .wordlists import read_words

_END = r"(?![A-Za-z0-9_-])"
_START = r"(?<![A-Za-z0-9])"

#: Name of the form, and its pattern.
PROVIDER_KEYS: tuple[tuple[str, str], ...] = (
    ("anthropic", r"sk-ant-[A-Za-z0-9_-]{20,}"),
    ("openai", r"sk-(?:proj-|svcacct-|admin-)?(?!ant-)[A-Za-z0-9_-]{20,}"),
    ("aws_access_key_id", r"(?:A3T[A-Z0-9]|AKIA|ASIA|ABIA|ACCA)[A-Z2-7]{16}"),
    ("github", r"(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})"),
    ("gitlab", r"gl(?:pat|dt|rt|cbt|ptt|ft|soat)-[A-Za-z0-9_.-]{20,}"),
    ("slack", r"xox[abeoprs]-[A-Za-z0-9-]{20,}|xapp-\d-[A-Za-z0-9-]{20,}"),
    ("slack_webhook", r"hooks\.slack\.com/(?:services|workflows|triggers)/[A-Za-z0-9+/]{40,}"),
    ("teams_webhook", r"[a-z0-9]+\.webhook\.office\.com/webhookb2/[A-Za-z0-9@/-]{60,}"),
    ("stripe", r"(?:sk|rk|whsec)_(?:(?:test|live|prod)_)?[A-Za-z0-9]{16,}"),
    ("google_api", r"AIza[A-Za-z0-9_-]{35}"),
    ("google_oauth", r"ya29\.[A-Za-z0-9_-]{20,}|GOCSPX-[A-Za-z0-9_-]{20,}"),
    ("azure_client_secret", r"[A-Za-z0-9_~.]{3}\dQ~[A-Za-z0-9_~.-]{31,34}"),
    ("azure_storage", r"(?<=AccountKey=)[A-Za-z0-9+/]{40,}={0,2}"),
    ("huggingface", r"(?:hf|api_org)_[A-Za-z]{34,}"),
    ("npm", r"npm_[A-Za-z0-9]{36,}"),
    ("pypi", r"pypi-[A-Za-z0-9_-]{50,}"),
    ("sendgrid", r"SG\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}"),
    ("twilio", r"(?:SK|AC)[0-9a-fA-F]{32}"),
    ("databricks", r"dapi[a-f0-9]{32}(?:-\d)?"),
    ("digitalocean", r"do[opr]_v1_[a-f0-9]{64}"),
    ("shopify", r"shp(?:at|ca|pa|ss)_[a-fA-F0-9]{32}"),
    ("telegram", r"\d{8,10}:A[A-Za-z0-9_-]{34}"),
    ("atlassian", r"ATATT3[A-Za-z0-9_=-]{60,}"),
    ("terraform", r"[A-Za-z0-9]{14}\.atlasv1\.[A-Za-z0-9_=-]{60,}"),
    ("vault", r"hv[sb]\.[A-Za-z0-9_-]{24,}"),
    ("newrelic", r"NRAK-[A-Za-z0-9]{27}"),
    ("grafana", r"glsa_[A-Za-z0-9]{32}_[A-Fa-f0-9]{8}"),
    ("linear", r"lin_api_[A-Za-z0-9]{40}"),
    ("notion", r"ntn_[A-Za-z0-9]{40,}"),
    ("perplexity", r"pplx-[A-Za-z0-9]{40,}"),
    ("postman", r"PMAK-[A-Fa-f0-9]{24}-[A-Fa-f0-9]{34}"),
    ("age", r"AGE-SECRET-KEY-1[A-Z0-9]{58}"),
    ("jwt", r"ey[A-Za-z0-9_-]{15,}\.ey[A-Za-z0-9_-]{15,}(?:\.[A-Za-z0-9_-]*)?"),
)
_PROVIDER = re.compile(
    _START
    + "(?:"
    + "|".join(f"(?P<{name}>{pattern})" for name, pattern in PROVIDER_KEYS)
    + ")"
    + _END
)

# The end marker can be missing when a page or a cell cuts the block.
_PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
    r"(?:[\s\S]{0,20000}?-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----"
    r"|[A-Za-z0-9+/=\s:,-]{0,20000})"
)
_URL_LOGIN = re.compile(
    r"\b[a-z][a-z0-9+.-]{1,20}://(?P<login>[^\s:/@\"'<>]*:[^\s/@\"'<>]+)@", re.I
)
_AUTH_HEADER = re.compile(
    r"\b(?:Bearer|Basic|Token)[ \t]+(?P<value>[A-Za-z0-9+/_.~-]{16,}={0,2})", re.I
)
_ASSIGNED_KEY = re.compile(
    r"\b[\w.-]{0,40}(?:api[ _-]?key|access[ _-]?key|secret[ _-]?key|account[ _-]?key|"
    r"client[ _-]?secret|auth[ _-]?token|access[ _-]?token|secret|token|credentials?|"
    r"schl(?:ü|ue)ssel|cl[ée]|clave)[\w-]{0,20}[\"']?[ \t]*(?:=>|:=|=|:)[ \t]*[\"'`]?"
    r"(?P<value>[A-Za-z0-9+/_.~=-]{12,200})",
    re.I,
)
_PASSWORD = re.compile(
    r"(?:\b|_)(?:pass(?:word|wd|phrase|code)|pwd|passwor[dt]|kennwort|kenn?ung|"
    r"mot de passe|mdp|contrase(?:ñ|n)a|clave de acceso|pin(?:[ -]?code)?)\b[\"']?"
    r"(?P<link>[ \t]*(?:=>|:=|=|:)[ \t]*|[ \t]+(?:is|was|ist|lautet|est|es)[ \t]*:?[ \t]+)"
    r"(?:(?P<quote>[\"'`])(?P<quoted>[^\n]{4,128}?)(?P=quote)|[\"'`]?(?P<value>[^\s\"'`<>]{4,128}))",
    re.I,
)
# "Password: required" describes a password. It is not one.
_NOT_A_PASSWORD = read_words("not_passwords.txt")


def find_secrets(text: str) -> Iterator[Finding]:
    for match in _PRIVATE_KEY.finditer(text):
        yield Finding(*match.span(), DataType.PRIVATE_KEY, "private_key_block")
    for match in _PROVIDER.finditer(text):
        yield Finding(*match.span(), DataType.ACCESS_KEY, f"key_form:{match.lastgroup}")
    for match in _URL_LOGIN.finditer(text):
        yield Finding(*match.span("login"), DataType.PASSWORD, "login_in_url")
    for match in _AUTH_HEADER.finditer(text):
        if _looks_random(match["value"]):
            yield Finding(*match.span("value"), DataType.ACCESS_KEY, "authorization_header")
    for match in _ASSIGNED_KEY.finditer(text):
        if _looks_random(match["value"]):
            yield Finding(*match.span("value"), DataType.ACCESS_KEY, "named_key")
    for match in _PASSWORD.finditer(text):
        name = "quoted" if match["quoted"] else "value"
        start, value = match.start(name), match[name]
        if name == "value":
            value = value.rstrip(".,;:!?)")
        if _is_password(value, spoken=match["link"].strip(" \t:").isalpha()):
            yield Finding(start, start + len(value), DataType.PASSWORD, "named_password")


def _is_password(value: str, *, spoken: bool) -> bool:
    if len(value) < 4 or value.casefold() in _NOT_A_PASSWORD:
        return False
    if set(value) <= set("*•xX.…_-"):
        return False  # already hidden
    has_digit = any(char.isdigit() for char in value)
    has_letter = any(char.isalpha() for char in value)
    has_sign = any(not char.isalnum() for char in value.strip("-'"))
    if spoken:
        # "The password is long": a sentence, unless the word looks like a password.
        return has_digit or (has_letter and has_sign)
    return True


def _looks_random(value: str) -> bool:
    """A long value with digits and many different characters, unlike a word or a path."""
    core = value.rstrip("=")
    if len(core) < 12 or not any(char.isdigit() for char in core):
        return False
    if not any(char.isalpha() for char in core):
        return False
    counts = Counter(core)
    entropy = -sum(n / len(core) * math.log2(n / len(core)) for n in counts.values())
    return entropy >= 3.0

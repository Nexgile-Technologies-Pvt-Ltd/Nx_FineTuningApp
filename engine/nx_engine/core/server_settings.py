"""Reads the settings of a team server: variables of the environment, and one file for each secret.

A secret is never a variable, because every program that the engine starts would inherit it. The Helm chart in
`server/chart` sets all of these.

| Variable | What it is |
| --- | --- |
| `NX_INSTALLATION` | the name of this installation, such as `team-ai/nx` |
| `NX_DATA_DIR` | a folder for unfinished files, logs and training runs |
| `NX_SECRETS_DIR` | the folder with the files below |
| `NX_PORT` | where the API listens, 8000 if empty |
| `NX_SIGN_IN` | `1` when people sign in through the login service of their company (docs/sign-in.md) |
| `NX_CA_FILE` | more certificates to trust (PEM) |
| `NX_DATABASE_HOST`, `_PORT`, `_NAME`, `_USER` | the PostgreSQL database |
| `NX_DATABASE_TLS` | `verify`, or `off` when something else protects the connection |
| `NX_STORAGE_KIND` | `s3` for every storage that speaks the S3 protocol, or `azure` |
| `NX_STORAGE_BUCKET`, `_PREFIX`, `_REGION`, `_ENDPOINT` | the storage. No endpoint means Amazon S3 |

| File | What it is |
| --- | --- |
| `token` | what a caller of the API has to send, at least 32 characters. Not needed with `NX_SIGN_IN` |
| `database-password` | |
| `storage-access-key`, `storage-secret-key` | both or none. Without them, the pod has its own right to use the
bucket. In Azure: the name of the storage account and its key |
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from .errors import InvalidError
from .settings import Bucket, DatabaseServer, ServerSettings, Settings

MIN_TOKEN = 32


class SettingsMissingError(InvalidError):
    """The server cannot start with these settings."""

    code = "core.server_settings"
    title = "The settings of the server are not complete"

    def __init__(self, problems: list[str]) -> None:
        super().__init__(
            " ".join(problems),
            next_step="Correct the values of the Helm chart, then install again.",
        )


def read(environment: Mapping[str, str]) -> Settings:
    """Return the settings, or raise one error that names everything that is missing or wrong."""
    problems: list[str] = []

    def value(name: str, usual: str | None = None) -> str:
        found = environment.get(name, "").strip() or usual
        if found is None:
            problems.append(f"{name} is not set.")
        return found or ""

    def number(name: str, usual: int) -> int:
        text = value(name, str(usual))
        if text.isascii() and text.isdigit() and 0 < int(text) < 65536:
            return int(text)
        problems.append(f"{name} has to be a port number.")
        return usual

    secrets = Path(value("NX_SECRETS_DIR", "/run/nx/secrets"))

    def secret(name: str, *, needed: bool = True) -> str | None:
        try:
            # Many tools end a file with a line break, and none of these values holds one.
            found = (secrets / name).read_text(encoding="utf-8").strip("\r\n")
        except (OSError, UnicodeDecodeError):
            found = ""
        if not found and needed:
            problems.append(f"The secret `{name}` is missing.")
        return found or None

    sign_in = value("NX_SIGN_IN", "0") == "1"
    token = secret("token", needed=not sign_in) or ""
    if token and len(token) < MIN_TOKEN:
        problems.append(f"The secret `token` needs at least {MIN_TOKEN} characters.")
    tls = value("NX_DATABASE_TLS", "verify")
    if tls not in ("verify", "off"):
        problems.append("NX_DATABASE_TLS has to be `verify` or `off`.")
    database = DatabaseServer(
        host=value("NX_DATABASE_HOST"),
        port=number("NX_DATABASE_PORT", 5432),
        name=value("NX_DATABASE_NAME", "nx"),
        user=value("NX_DATABASE_USER", "nx"),
        password=secret("database-password") or "",
        encrypted=tls != "off",
    )
    keys = secret("storage-access-key", needed=False), secret("storage-secret-key", needed=False)
    if (keys[0] is None) != (keys[1] is None):
        problems.append("Set both `storage-access-key` and `storage-secret-key`, or none.")
    endpoint = value("NX_STORAGE_ENDPOINT", "")
    if endpoint and not endpoint.startswith(("https://", "http://")):
        problems.append("NX_STORAGE_ENDPOINT has to start with https:// or http://.")
    kind = value("NX_STORAGE_KIND", "s3")
    if kind not in ("s3", "azure"):
        problems.append("NX_STORAGE_KIND has to be `s3` or `azure`.")
    if kind == "azure" and not endpoint:
        problems.append(
            "NX_STORAGE_ENDPOINT is not set. Azure needs the address of the storage account."
        )
    installation = value("NX_INSTALLATION")
    bucket = Bucket(
        name=value("NX_STORAGE_BUCKET"),
        kind="azure" if kind == "azure" else "s3",
        prefix=value("NX_STORAGE_PREFIX", installation),
        region=value("NX_STORAGE_REGION", "us-east-1"),
        endpoint=endpoint or None,
        access_key=keys[0],
        secret_key=keys[1],
    )
    ca_file = Path(value("NX_CA_FILE", "")) if environment.get("NX_CA_FILE") else None
    if ca_file and not ca_file.is_file():
        problems.append(f"The file {ca_file} of NX_CA_FILE does not exist.")
    server = ServerSettings(
        installation=installation,
        database=database,
        bucket=bucket,
        port=number("NX_PORT", 8000),
        sign_in=sign_in,
        ca_file=ca_file,
    )
    data_dir = Path(value("NX_DATA_DIR", "/data"))
    if problems:
        raise SettingsMissingError(problems)
    common = Settings.from_env(data_dir=data_dir, token=token)
    return replace(common, server=server)

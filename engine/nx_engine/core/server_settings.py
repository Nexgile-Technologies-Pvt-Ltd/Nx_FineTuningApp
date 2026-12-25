"""Reads the settings of a team server: variables of the environment, and one file for each secret.

A secret is never a variable, because every program that the engine starts would inherit it. The Helm chart in
`server/chart` sets all of these.

| Variable | What it is |
| --- | --- |
| `NX_INSTALLATION` | the name of this installation, such as `team-ai/nx` |
| `NX_NAME` | what people call this server. The desktop app proposes it when somebody connects. May be empty |
| `NX_DATA_DIR` | a folder for unfinished files, logs and training runs |
| `NX_SECRETS_DIR` | the folder with the files below |
| `NX_PORT` | where the API listens, 8000 if empty |
| `NX_TLS_DIR` | a folder with `tls.crt` and `tls.key`, so that the API speaks HTTPS itself (`core/own_certificate.py`).
Empty: something in front of it does |
| `NX_SIGN_IN` | `1` when people sign in through the login service of their company (docs/sign-in.md) |
| `NX_CA_FILE` | more certificates to trust (PEM) |
| `NX_GATEWAYS` | the name that leads to the pods of the gateway (`core/gateways.py`). Empty: the engine runs one itself |
| `NX_GATEWAY_PORT` | where the gateways take the requests of agents, 17860 if empty |
| `NX_GATEWAY_ADDRESS` | what agents call, such as `https://agents.example.com` |
| `NX_DATABASE_HOST`, `_PORT`, `_NAME`, `_USER` | the PostgreSQL database |
| `NX_DATABASE_TLS` | `verify`, or `off` when something else protects the connection |
| `NX_STORAGE_KIND` | `s3` for every storage that speaks the S3 protocol, or `azure` |
| `NX_STORAGE_BUCKET`, `_PREFIX`, `_REGION`, `_ENDPOINT` | the storage. No endpoint means Amazon S3 |
| `NX_BUNDLE` | `1`: the pod has copied models and packs of a bundle to its volume (`core/bundle_files.py`) |
| `NX_TRACES_TO` | an OpenTelemetry collector that gets the traces, such as `http://collector:4318`. Empty: nobody |
| `NX_METRICS_PORT` | where Prometheus reads the metrics. Empty: nowhere |
| `NX_LOG_CONTENT` | `1`: the log also shows the text of unexpected errors, which can hold a part of a document |
| `NX_BACKUP_BUCKET` | where the backups go (E02.3). Empty: there are none |
| `NX_BACKUP_KIND`, `_PREFIX`, `_REGION`, `_ENDPOINT` | as for the storage |
| `NX_BACKUP_EVERY_MINUTES`, `NX_BACKUP_KEEP_HOURS`, `NX_BACKUP_KEEP_DAYS` | how often, and how long they stay |

| File | What it is |
| --- | --- |
| `token` | what a caller of the API has to send, at least 32 characters. Not needed with `NX_SIGN_IN` |
| `encryption-key` | what locks the secrets and files of the server, 32 random bytes in Base64. `security` reads it |
| `key-service.json`, `key-service-login` | in place of `encryption-key`: the key service of the customer, which locks
the key of the server, and the password for it. See docs/customer-keys.md. `security` reads both |
| `database-password` | |
| `storage-access-key`, `storage-secret-key` | both or none. Without them, the pod has its own right to use the
bucket. In Azure: the name of the storage account and its key |
| `backup-key` | what seals the backups, at least 32 characters. New ones are sealed with the first line. Keep older
keys as more lines, as long as there are backups that need them |
| `backup-access-key`, `backup-secret-key` | as for the storage. Without them, the pod has its own right |
| `gateway-key` | with `NX_GATEWAYS`: what the engine and the gateways know each other by, at least 32 characters |
| `traces-headers` | what the collector wants to see, one `name: value` on each line |
| `licence` | the licence file (E02.4), see `core/licence.py` |
"""

from __future__ import annotations

import os
import ssl
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from . import pipes
from .errors import InvalidError
from .own_certificate import OwnCertificate
from .settings import (
    BackupSettings,
    Bucket,
    DatabaseServer,
    GatewaySettings,
    ServerSettings,
    Settings,
    TelemetrySettings,
)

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

    def number(name: str, usual: int, what: str = "a port number", most: int = 65535) -> int:
        text = value(name, str(usual))
        if text.isascii() and text.isdigit() and 0 < int(text) <= most:
            return int(text)
        problems.append(f"{name} has to be {what}.")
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

    def bucket(part: str) -> Bucket:
        """Read `NX_STORAGE_...` with its two secrets, or `NX_BACKUP_...`."""
        small = part.lower()
        keys = [secret(f"{small}-{it}-key", needed=False) for it in ("access", "secret")]
        if (keys[0] is None) != (keys[1] is None):
            problems.append(f"Set both `{small}-access-key` and `{small}-secret-key`, or none.")
        endpoint = value(f"NX_{part}_ENDPOINT", "")
        if endpoint and not endpoint.startswith(("https://", "http://")):
            problems.append(f"NX_{part}_ENDPOINT has to start with https:// or http://.")
        kind = value(f"NX_{part}_KIND", "s3")
        if kind not in ("s3", "azure"):
            problems.append(f"NX_{part}_KIND has to be `s3` or `azure`.")
        if kind == "azure" and not endpoint:
            problems.append(
                f"NX_{part}_ENDPOINT is not set. Azure needs the address of the storage account."
            )
        return Bucket(
            name=value(f"NX_{part}_BUCKET"),
            kind="azure" if kind == "azure" else "s3",
            prefix=value(f"NX_{part}_PREFIX", installation),
            region=value(f"NX_{part}_REGION", "us-east-1"),
            endpoint=endpoint or None,
            access_key=keys[0],
            secret_key=keys[1],
        )

    def backup() -> BackupSettings | None:
        if not environment.get("NX_BACKUP_BUCKET", "").strip():
            return None
        lines = (line.strip() for line in (secret("backup-key") or "").splitlines())
        keys = [line for line in lines if line]
        if any(len(key) < MIN_TOKEN for key in keys):
            problems.append(f"Each line of the secret `backup-key` needs {MIN_TOKEN} characters.")
        there = bucket("BACKUP")
        if (there.endpoint, there.name) == (storage.endpoint, storage.name):
            problems.append("The backups need a bucket of their own, not that of the storage.")
        usual = BackupSettings(there, tuple(keys))
        return replace(
            usual,
            every_minutes=number(
                "NX_BACKUP_EVERY_MINUTES", usual.every_minutes, "1 to 1440 minutes", 1440
            ),
            keep_hours=number("NX_BACKUP_KEEP_HOURS", usual.keep_hours, "a number of hours"),
            keep_days=number("NX_BACKUP_KEEP_DAYS", usual.keep_days, "a number of days"),
        )

    installation = value("NX_INSTALLATION")
    storage = bucket("STORAGE")
    ca_file = Path(value("NX_CA_FILE", "")) if environment.get("NX_CA_FILE") else None
    if ca_file and not ca_file.is_file():
        problems.append(f"The file {ca_file} of NX_CA_FILE does not exist.")
    gateways = None
    if host := value("NX_GATEWAYS", ""):
        key = secret("gateway-key") or ""
        if key and len(key) < pipes.MIN_KEY:
            problems.append(f"The secret `gateway-key` needs at least {pipes.MIN_KEY} characters.")
        port = number("NX_GATEWAY_PORT", 17860)
        gateways = GatewaySettings(host, key, port, value("NX_GATEWAY_ADDRESS", ""))
    traces_to = value("NX_TRACES_TO", "")
    if traces_to and not traces_to.startswith(("https://", "http://")):
        problems.append("NX_TRACES_TO has to start with https:// or http://.")
    telemetry = TelemetrySettings(
        traces_to=traces_to,
        headers=_headers(secret("traces-headers", needed=False) or "", problems),
        metrics_port=number("NX_METRICS_PORT", 0) if value("NX_METRICS_PORT", "") else 0,
    )
    server = ServerSettings(
        installation=installation,
        name=value("NX_NAME", ""),
        database=database,
        bucket=storage,
        port=number("NX_PORT", 8000),
        sign_in=sign_in,
        ca_file=ca_file,
        tls_dir=certificate_in(value("NX_TLS_DIR", ""), problems),
        secrets=_names(secrets),
        backup=backup(),
        licence=secret("licence", needed=False),
        has_bundle=value("NX_BUNDLE", "0") == "1",
        gateways=gateways,
        telemetry=telemetry,
    )
    data_dir = Path(value("NX_DATA_DIR", "/data"))
    if problems:
        raise SettingsMissingError(problems)
    common = Settings.from_env(data_dir=data_dir, token=token)
    return replace(common, server=server)


def certificate_in(folder: str, problems: list[str]) -> Path | None:
    """Look at the certificate for our own port, and say what is wrong with it."""
    if not folder:
        return None
    try:
        OwnCertificate(Path(folder))
    except FileNotFoundError as error:
        problems.append(f"The file {error.filename} of NX_TLS_DIR does not exist.")
    except (OSError, ssl.SSLError):
        problems.append(
            f"The files tls.crt and tls.key in {folder} are no certificate with its key, both in PEM and the key "
            "without a password."
        )
    return Path(folder)


def _headers(text: str, problems: list[str]) -> tuple[tuple[str, str], ...]:
    found = []
    for line in filter(None, map(str.strip, text.splitlines())):
        name, colon, content = line.partition(":")
        if not colon or not name.strip():
            problems.append("Each line of the secret `traces-headers` has to be `name: value`.")
            break
        found.append((name.strip(), content.strip()))
    return tuple(found)


def _names(folder: Path) -> tuple[str, ...]:
    """Kubernetes puts each secret there as a file, and a few folders of its own that begin with dots."""
    if not folder.is_dir():
        return ()
    return tuple(sorted(file.name for file in folder.iterdir() if not file.name.startswith("..")))


OF_THE_IMAGE = Path("/etc/ssl/certs/ca-certificates.crt")


def trust_more(ca_file: Path, folder: Path) -> None:
    """Let every library of this process, and every program that it starts, trust the company's certificates too.

    `SSL_CERT_FILE` takes the place of the usual list and does not add to it, so this writes one file with both.
    """
    known = OF_THE_IMAGE.read_text(encoding="utf-8") if OF_THE_IMAGE.is_file() else ""
    folder.mkdir(parents=True, exist_ok=True)
    both = folder / "trusted.pem"
    both.write_text(f"{known}\n{ca_file.read_text(encoding='utf-8')}", encoding="utf-8")
    os.environ["SSL_CERT_FILE"] = str(both)

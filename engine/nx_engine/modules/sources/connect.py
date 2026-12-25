"""The kinds of source, what each needs to know, and how to open it."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from nx_engine.contracts.security import EgressPurpose, Security
from nx_engine.contracts.sources import SourcesError
from nx_engine.modules.sources.connectors import (
    azure_blob,
    google_drive,
    google_storage,
    sharepoint,
)
from nx_engine.modules.sources.connectors.aws import AwsSignIn, endpoint, sign_in_hosts
from nx_engine.modules.sources.connectors.azure_blob import AzureBlobConnector
from nx_engine.modules.sources.connectors.base import Access, Connector, read_secret
from nx_engine.modules.sources.connectors.confluence import (
    SERVICE as CONFLUENCE,
)
from nx_engine.modules.sources.connectors.confluence import (
    Api,
    ConfluenceConnector,
    SiteAuth,
    with_email,
)
from nx_engine.modules.sources.connectors.confluence_cloud import GATEWAY, MEDIA_HOST, CloudApi
from nx_engine.modules.sources.connectors.confluence_server import ServerApi
from nx_engine.modules.sources.connectors.google import (
    TOKEN_HOST,
    GoogleApp,
    GoogleTokens,
    ask_with_key,
    ask_with_sign_in,
    service_account,
)
from nx_engine.modules.sources.connectors.google_drive import GoogleDriveConnector
from nx_engine.modules.sources.connectors.google_storage import GoogleStorageConnector
from nx_engine.modules.sources.connectors.local import LocalFolderConnector
from nx_engine.modules.sources.connectors.microsoft import (
    GRAPH_HOST,
    LOGIN_HOST,
    MicrosoftApp,
    Tokens,
)
from nx_engine.modules.sources.connectors.s3 import S3Connector
from nx_engine.modules.sources.connectors.sharepoint import SharePointConnector
from nx_engine.modules.sources.connectors.smb import Share, SmbConnector
from nx_engine.modules.sources.connectors.web import BearerAuth, Web
from nx_engine.modules.sources.settings import (
    AzureBlobSettings,
    AzureSignIn,
    ConfluenceAt,
    ConfluenceSettings,
    GoogleDriveSettings,
    GoogleSignInWith,
    GoogleStorageSettings,
    LocalFolderSettings,
    S3Settings,
    S3SignIn,
    Settings,
    ShareAt,
    SharePointSettings,
    SignInWith,
    SmbSettings,
    StoreAt,
    UploadsSettings,
)

UPLOADS = "uploads"
CLIENT_SECRET = "client_secret"
SIGN_IN = "sign_in"
"""What Microsoft or Google gives after a user signed in. The user never types it."""
SECRET_KEY = "secret_key"
"""The secret access key of S3."""
ACCOUNT_KEY = "account_key"
SIGNATURE = "signature"
"""The shared access signature of Azure Storage."""
KEY_FILE = "key_file"
"""The key file of a service account of Google, which is JSON."""
TOKEN = "token"
"""An API token or a personal access token of Confluence."""
PASSWORD = "password"
"""Of the user of a file share."""
_HTTPS = 443
_HTTP = 80


class SettingsError(SourcesError):
    code = "sources.settings_not_valid"
    status = 422


class InvalidInputError(SourcesError):
    code = "sources.input_not_valid"
    status = 422


@dataclass(frozen=True, slots=True)
class Address:
    """A computer that the app has to reach for a source."""

    host: str
    port: int
    internal: bool = False
    """It is in the network of the company, and not on the internet."""

    @property
    def name(self) -> str:
        """As the user sees it, and says yes to it."""
        return self.host if self.port == _HTTPS else f"{self.host}:{self.port}"


@dataclass(frozen=True)
class SourceKind:
    label: str
    settings: type[Settings]
    secrets: tuple[str, ...]
    """Names of the values that go to ``security.secrets``."""
    open: Callable[[Any, Access], Connector] | None
    """Gets the checked settings."""
    addresses: Callable[[Any], tuple[Address, ...]] = lambda _: ()
    """What it connects to. The user has to allow each of them."""
    hidden_secrets: tuple[str, ...] = ()
    """Secrets that the app gets by itself, so nobody enters them."""
    browser_app: Callable[[Any], MicrosoftApp | GoogleApp | None] = lambda _: None
    """What a person signs in with in the browser, if one does."""
    is_local: bool = True
    """Works without a connection to another computer, as far as the app can know."""


def _open_local(settings: LocalFolderSettings, _: Access) -> Connector:
    return LocalFolderConnector(
        settings.folder, download_online_files=settings.download_online_files
    )


def _tokens(access: Access, app: MicrosoftApp, *, by_user: bool) -> Tokens:
    return Tokens(
        access.security,
        app,
        secret_name=None if by_user else secret_name(access.source_id, CLIENT_SECRET),
        cache_name=secret_name(access.source_id, SIGN_IN) if by_user else None,
    )


def _sharepoint_app(settings: SharePointSettings) -> MicrosoftApp:
    return MicrosoftApp(
        settings.tenant, settings.client_id, sharepoint.GRAPH_SCOPES, sharepoint.not_allowed
    )


def _open_sharepoint(settings: SharePointSettings, access: Access) -> Connector:
    by_user = settings.sign_in is SignInWith.USER
    return SharePointConnector(
        access,
        _tokens(access, _sharepoint_app(settings), by_user=by_user),
        client_id=settings.client_id,
        site=settings.site,
        library=settings.library,
        folder=settings.folder,
    )


def _sharepoint_addresses(settings: SharePointSettings) -> tuple[Address, ...]:
    hosts = (settings.host, GRAPH_HOST, LOGIN_HOST)
    return tuple(Address(host, _HTTPS) for host in hosts)


def _open_s3(settings: S3Settings, access: Access) -> Connector:
    by_profile = settings.sign_in is S3SignIn.PROFILE
    sign_in = AwsSignIn(
        access.security,
        region=settings.region,
        key_id=None if by_profile else settings.key_id,
        secret_name=None if by_profile else secret_name(access.source_id, SECRET_KEY),
        profile=settings.profile if by_profile else None,
        role=settings.role_to_take,
        external_id=settings.external_id,
    )
    return S3Connector(
        access,
        sign_in,
        region=settings.region,
        address=settings.other_address,
        bucket=settings.bucket,
        prefix=settings.prefix,
    )


def _s3_addresses(settings: S3Settings) -> tuple[Address, ...]:
    other = settings.other_address
    if other is None:
        store = Address(endpoint("s3", settings.region).host, _HTTPS)
    else:
        parts = urlsplit(other)
        port = parts.port or (_HTTPS if parts.scheme == "https" else _HTTP)
        store = Address(parts.hostname or "", port, internal=settings.store is StoreAt.INSIDE)
    profile = settings.profile if settings.sign_in is S3SignIn.PROFILE else None
    hosts = sign_in_hosts(settings.region, profile, settings.role_to_take)
    return (store, *(Address(host, _HTTPS) for host in hosts))


def _azure_app(settings: AzureBlobSettings) -> MicrosoftApp | None:
    if settings.sign_in not in {AzureSignIn.APP, AzureSignIn.USER}:
        return None
    assert settings.tenant is not None and settings.client_id is not None
    return MicrosoftApp(
        settings.tenant, settings.client_id, azure_blob.STORAGE_SCOPES, azure_blob.not_allowed
    )


def _open_azure(settings: AzureBlobSettings, access: Access) -> Connector:
    app = _azure_app(settings)
    tokens: Tokens | None = None
    auth: httpx.Auth
    if app is not None:
        tokens = _tokens(access, app, by_user=settings.sign_in is AzureSignIn.USER)
        auth = BearerAuth(tokens, host=settings.host, service=azure_blob.SERVICE)
    elif settings.sign_in is AzureSignIn.KEY:
        key = secret_name(access.source_id, ACCOUNT_KEY)
        auth = azure_blob.SharedKeyAuth(
            settings.account_name, partial(read_secret, access.security, key, "access key")
        )
    else:
        signature = secret_name(access.source_id, SIGNATURE)
        auth = azure_blob.SignatureAuth(
            partial(read_secret, access.security, signature, "shared access signature")
        )
    return AzureBlobConnector(
        access,
        auth,
        address=settings.account,
        container=settings.container,
        prefix=settings.prefix,
        uses_role=app is not None,
        close=tokens.close if tokens is not None else lambda: None,
    )


def _azure_addresses(settings: AzureBlobSettings) -> tuple[Address, ...]:
    hosts = [settings.host, *([LOGIN_HOST] if _azure_app(settings) else [])]
    return tuple(Address(host, _HTTPS) for host in hosts)


def _google_app(
    settings: GoogleDriveSettings | GoogleStorageSettings, scopes: tuple[str, ...]
) -> GoogleApp | None:
    if settings.sign_in is not GoogleSignInWith.USER:
        return None
    assert settings.client_id is not None
    return GoogleApp(settings.client_id, scopes)


def _google_tokens(access: Access, app: GoogleApp | None, scopes: tuple[str, ...]) -> GoogleTokens:
    security, source_id = access.security, access.source_id
    if app is None:
        question = ask_with_key(security, secret_name(source_id, KEY_FILE))
    else:
        question = ask_with_sign_in(
            security,
            app,
            sign_in=secret_name(source_id, SIGN_IN),
            client_secret=secret_name(source_id, CLIENT_SECRET),
        )
    return GoogleTokens(security, scopes, question)


def _drive_app(settings: GoogleDriveSettings) -> GoogleApp | None:
    return _google_app(settings, google_drive.SCOPES)


def _open_google_drive(settings: GoogleDriveSettings, access: Access) -> Connector:
    app = _drive_app(settings)
    key = secret_name(access.source_id, KEY_FILE)

    def reader() -> str:
        return service_account(access.security, key).email

    return GoogleDriveConnector(
        access,
        _google_tokens(access, app, google_drive.SCOPES),
        drive=settings.drive,
        folder=settings.folder,
        reader=reader if app is None else None,
    )


def _google_drive_addresses(_: GoogleDriveSettings) -> tuple[Address, ...]:
    return (Address(google_drive.HOST, _HTTPS), Address(TOKEN_HOST, _HTTPS))


def _storage_app(settings: GoogleStorageSettings) -> GoogleApp | None:
    return _google_app(settings, google_storage.SCOPES)


def _open_google_storage(settings: GoogleStorageSettings, access: Access) -> Connector:
    app = _storage_app(settings)

    def project() -> str | None:
        if settings.project or app is not None:
            return settings.project
        return service_account(access.security, secret_name(access.source_id, KEY_FILE)).project

    return GoogleStorageConnector(
        access,
        _google_tokens(access, app, google_storage.SCOPES),
        project=project,
        bucket=settings.bucket,
        prefix=settings.prefix,
    )


def _google_storage_addresses(_: GoogleStorageSettings) -> tuple[Address, ...]:
    return (Address(google_storage.HOST, _HTTPS), Address(TOKEN_HOST, _HTTPS))


def _open_confluence(settings: ConfluenceSettings, access: Access) -> Connector:
    secret = secret_name(access.source_id, TOKEN)
    token = partial(read_secret, access.security, secret, "API token")
    base = settings.base
    in_cloud = settings.at is ConfluenceAt.CLOUD
    if in_cloud:
        header = with_email(settings.email or "", token)
        start = f"https://{GATEWAY}" if settings.token_has_scopes else base
        auth = SiteAuth(header, start=start, open_to=base)
    else:
        auth = SiteAuth(lambda: f"Bearer {token()}", start=base)
    # The cloud only says where the content of an attachment is. A server that leads somewhere
    # else means its sign-in page.
    web = Web(access, service=CONFLUENCE, auth=auth, follow_redirects=in_cloud)
    api: Api = (
        CloudApi(web, site=base, with_scopes=settings.token_has_scopes)
        if in_cloud
        else ServerApi(web, address=base)
    )
    return ConfluenceConnector(access, web, api, space=settings.space)


def _confluence_addresses(settings: ConfluenceSettings) -> tuple[Address, ...]:
    parts = urlsplit(settings.base)
    port = parts.port or (_HTTPS if parts.scheme == "https" else _HTTP)
    site = Address(parts.hostname or "", port, internal=settings.at is ConfluenceAt.INSIDE)
    if settings.at is not ConfluenceAt.CLOUD:
        return (site,)
    hosts = [*([GATEWAY] if settings.token_has_scopes else []), MEDIA_HOST]
    return (site, *(Address(host, _HTTPS) for host in hosts))


def _open_smb(settings: SmbSettings, access: Access) -> Connector:
    password = secret_name(access.source_id, PASSWORD)

    def connect() -> Share:
        # Only loaded when somebody has a file share.
        from nx_engine.modules.sources.connectors import smb_share

        return smb_share.connect(
            access,
            host=settings.host,
            port=settings.port,
            share=settings.share,
            user=settings.user,
            password=partial(read_secret, access.security, password, "password"),
            must_encrypt=settings.at is ShareAt.INTERNET or access.is_server,
        )

    return SmbConnector(
        access, connect, name=f"\\\\{settings.host}\\{settings.share}", folder=settings.folder
    )


def _smb_addresses(settings: SmbSettings) -> tuple[Address, ...]:
    return (Address(settings.host, settings.port, internal=settings.at is ShareAt.INSIDE),)


KINDS: Mapping[str, SourceKind] = {
    UPLOADS: SourceKind("Uploads", UploadsSettings, (), None),
    LocalFolderConnector.kind: SourceKind(
        "Folder on this computer", LocalFolderSettings, (), _open_local
    ),
    SharePointConnector.kind: SourceKind(
        "SharePoint",
        SharePointSettings,
        (CLIENT_SECRET,),
        _open_sharepoint,
        _sharepoint_addresses,
        hidden_secrets=(SIGN_IN,),
        browser_app=_sharepoint_app,
        is_local=False,
    ),
    S3Connector.kind: SourceKind(
        "Amazon S3",
        S3Settings,
        (SECRET_KEY,),
        _open_s3,
        _s3_addresses,
        is_local=False,
    ),
    AzureBlobConnector.kind: SourceKind(
        "Azure Blob Storage",
        AzureBlobSettings,
        (ACCOUNT_KEY, SIGNATURE, CLIENT_SECRET),
        _open_azure,
        _azure_addresses,
        hidden_secrets=(SIGN_IN,),
        browser_app=_azure_app,
        is_local=False,
    ),
    GoogleDriveConnector.kind: SourceKind(
        "Google Drive",
        GoogleDriveSettings,
        (KEY_FILE, CLIENT_SECRET),
        _open_google_drive,
        _google_drive_addresses,
        hidden_secrets=(SIGN_IN,),
        browser_app=_drive_app,
        is_local=False,
    ),
    GoogleStorageConnector.kind: SourceKind(
        "Google Cloud Storage",
        GoogleStorageSettings,
        (KEY_FILE, CLIENT_SECRET),
        _open_google_storage,
        _google_storage_addresses,
        hidden_secrets=(SIGN_IN,),
        browser_app=_storage_app,
        is_local=False,
    ),
    ConfluenceConnector.kind: SourceKind(
        "Confluence",
        ConfluenceSettings,
        (TOKEN,),
        _open_confluence,
        _confluence_addresses,
        is_local=False,
    ),
    SmbConnector.kind: SourceKind(
        "File share",
        SmbSettings,
        (PASSWORD,),
        _open_smb,
        _smb_addresses,
        is_local=False,
    ),
}


def find_kind(kind: str) -> SourceKind:
    found = KINDS.get(kind)
    if found is None:
        raise SettingsError(
            f"The app does not know the kind of source “{kind}”.",
            f"Choose one of these: {', '.join(sorted(KINDS))}.",
        )
    return found


def check_settings(kind: str, values: Mapping[str, Any]) -> Settings:
    try:
        checked = find_kind(kind).settings.model_validate(dict(values))
    except ValidationError as error:
        # The text of the error holds the values, which can be a secret in the wrong field.
        raise _wrong_settings(
            {".".join(str(part) for part in e["loc"]) for e in error.errors()}
        ) from None
    if checked.missing():
        raise _wrong_settings(checked.missing())
    return checked


def _wrong_settings(fields: Iterable[str]) -> SettingsError:
    return SettingsError(
        f"These settings are missing or not valid: {', '.join(sorted(fields))}.",
        "Correct them and save again.",
    )


def open_connector(kind: str, settings: Mapping[str, Any], access: Access) -> Connector:
    found = find_kind(kind)
    if found.open is None:
        raise SettingsError("Uploads have no connection to open.", "Add files instead.")
    return found.open(check_settings(kind, settings), access)


def addresses(kind: str, settings: Mapping[str, Any]) -> tuple[Address, ...]:
    return find_kind(kind).addresses(check_settings(kind, settings))


def browser_app(kind: str, settings: Mapping[str, Any]) -> MicrosoftApp | GoogleApp:
    app = find_kind(kind).browser_app(check_settings(kind, settings))
    if app is None:
        raise InvalidInputError("This source needs no sign-in.", "Go on without it.")
    return app


def is_allowed(address: Address, security: Security) -> bool:
    """Whether the user, or the company, already said yes to this address."""
    return any(
        rule.purpose is EgressPurpose.SOURCE_SYNC
        and rule.port == address.port
        and (rule.internal or not address.internal)
        and _covers(rule.host, address.host)
        for rule in security.egress.rules()
    )


def _covers(allowed: str, host: str) -> bool:
    if allowed.startswith("*."):
        return host.lower().endswith(allowed[1:].lower())
    return allowed.lower() == host.lower()


def secret_name(source_id: str, field: str) -> str:
    return f"sources/{source_id}/{field}"

"""Keeps files in Azure Blob Storage, for a team server in Azure. See `object_storage.py` for the S3 protocol.

`tests/test_azure_storage.py` runs on Azurite, the test server of Microsoft: https://github.com/Azure/Azurite
"""

from __future__ import annotations

import io
import os
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from datetime import datetime
from functools import cached_property
from pathlib import Path
from typing import Any, BinaryIO, cast
from urllib.parse import urlsplit

from azure.core.credentials import AzureNamedKeyCredential  # egress: only a value
from azure.core.exceptions import (  # egress: only errors
    AzureError,
    ClientAuthenticationError,
    HttpResponseError,
    ResourceNotFoundError,
)
from azure.identity import (
    CredentialUnavailableError,  # egress: only an error
    WorkloadIdentityCredential,  # egress: see `_connecting`
)
from azure.storage.blob import ContainerClient, ExponentialRetry  # egress: see `_connecting`

from . import outside
from .object_storage import RemoteStore, StorageFullError, StorageUnreachableError, says_full
from .settings import ServerSettings

READ_AHEAD = 8 * 1024 * 1024
MICROSOFT = "https://login.microsoftonline.com/"


class AzureStore(RemoteStore):
    """A container of a storage account."""

    def __init__(self, server: ServerSettings) -> None:
        super().__init__(server.bucket.name, server.bucket.prefix)
        self._server = server
        self._hosts = [urlsplit(server.bucket.endpoint or "").hostname or ""]
        if not server.bucket.access_key:
            # Kubernetes gives the pod a token, and Microsoft exchanges it. Azure sets these variables for the pod:
            # https://learn.microsoft.com/azure/aks/workload-identity-overview
            lender = os.environ.get("AZURE_AUTHORITY_HOST") or MICROSOFT
            self._hosts.append(urlsplit(lender).hostname or "")

    @cached_property
    def _container(self) -> ContainerClient:
        bucket = self._server.bucket
        trusted: dict[str, Any] = (
            {"connection_verify": str(self._server.ca_file)} if self._server.ca_file else {}
        )
        keys: Any = (
            AzureNamedKeyCredential(bucket.access_key, bucket.secret_key or "")
            if bucket.access_key
            else WorkloadIdentityCredential(**trusted)
        )
        return ContainerClient(
            bucket.endpoint or "",
            bucket.name,
            credential=keys,
            connection_timeout=5,
            read_timeout=60,
            retry_policy=ExponentialRetry(initial_backoff=1, increment_base=2, retry_total=2),
            # A file has at most 50,000 blocks, so this allows 780 GB.
            max_block_size=16 * 1024 * 1024,
            **trusted,
        )

    @contextmanager
    def _connecting(self) -> Iterator[ContainerClient]:
        with ExitStack() as declared:
            for host in self._hosts:
                declared.enter_context(outside.connecting(host))
            yield self._container

    def add(self, file: Path, digest: str) -> None:
        with file.open("rb") as content, self._connecting() as container:
            # The client sends a large file in blocks. They become a file with the last request.
            container.upload_blob(self._key(digest), content, overwrite=True)
        file.unlink()

    def open(self, digest: str) -> BinaryIO:
        size = self.size(digest)
        if size is None:
            raise FileNotFoundError(digest)
        return cast(BinaryIO, io.BufferedReader(_BlobReader(self, digest, size), READ_AHEAD))

    def part(self, digest: str, start: int, length: int) -> bytes:
        """Load a part of a file."""
        with self._connecting() as container:
            found = container.download_blob(self._key(digest), offset=start, length=length)
            return bytes(found.readall())

    def size(self, digest: str) -> int | None:
        with self._connecting() as container:
            try:
                return int(container.get_blob_client(self._key(digest)).get_blob_properties().size)
            except ResourceNotFoundError as error:
                if _no_container(error):
                    raise
                return None

    def delete(self, digest: str) -> None:
        with self._connecting() as container:
            try:
                container.delete_blob(self._key(digest))
            except ResourceNotFoundError as error:
                if _no_container(error):
                    raise

    def listed(self) -> Iterator[tuple[str, datetime]]:
        pages = self._container.list_blobs(name_starts_with=self._prefix).by_page()
        while True:
            # Only the request is declared, not what the caller does with each file.
            with self._connecting():
                page = next(pages, None)
                found = [(it.name, it.last_modified) for it in page or ()]
            if page is None:
                return
            for name, added_at in found:
                yield name.rpartition("/")[2], added_at

    def _look(self) -> None:
        with self._connecting() as container:
            next(container.list_blobs(self._prefix, results_per_page=1).by_page(), None)

    @contextmanager
    def explained(self) -> Iterator[None]:
        try:
            yield
        except FileNotFoundError:
            raise
        except (CredentialUnavailableError, ValueError) as error:
            raise StorageUnreachableError(
                "no keys are set, and the pod has no right of its own."
            ) from error
        except ResourceNotFoundError as error:
            raise StorageUnreachableError(f"it has no container “{self._bucket}”.") from error
        except ClientAuthenticationError as error:
            raise StorageUnreachableError("it refuses the keys.") from error
        except HttpResponseError as error:
            if says_full(error.status_code, str(getattr(error, "error_code", None))):
                raise StorageFullError from error
            raise StorageUnreachableError(
                f"it refuses the request (HTTP {error.status_code})."
            ) from error
        except (AzureError, OSError) as error:
            raise StorageUnreachableError(
                f"no answer from {self._hosts[0]} ({type(error).__name__})."
            ) from error


def _no_container(error: ResourceNotFoundError) -> bool:
    return getattr(error, "error_code", None) == "ContainerNotFound"


class _BlobReader(io.RawIOBase):
    """Reads a file in parts, one request for each."""

    def __init__(self, store: AzureStore, digest: str, size: int) -> None:
        self._store = store
        self._digest = digest
        self._size = size
        self._place = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._place

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        start = {io.SEEK_SET: 0, io.SEEK_CUR: self._place, io.SEEK_END: self._size}[whence]
        if start + offset < 0:
            raise ValueError("a file has no place before its start")
        self._place = start + offset
        return self._place

    def readall(self) -> bytes:
        # Without this, Python would ask for a few kilobytes at a time.
        rest = self._size - self._place
        block = self._store.part(self._digest, self._place, rest) if rest > 0 else b""
        self._place += len(block)
        return block

    def readinto(self, buffer: memoryview) -> int:  # type: ignore[override]
        length = min(len(buffer), self._size - self._place)
        if length <= 0:
            return 0
        block = self._store.part(self._digest, self._place, length)
        buffer[: len(block)] = block
        self._place += len(block)
        return len(block)

"""Keeps files in object storage, for the team server (R2). Same calls as a folder.

This file speaks the S3 protocol, which Amazon, Google and most storage servers understand. Azure does not, so
it has a file of its own, `azure_storage.py`.
"""

from __future__ import annotations

import hashlib
import io
import os
import threading
from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import datetime
from functools import cached_property
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, BinaryIO, cast
from urllib.parse import urlsplit

import botocore.session  # egress: only the storage that the admin of the server names, see `outside.py`
from botocore import UNSIGNED  # egress: only a value
from botocore.config import Config  # egress: only settings
from botocore.credentials import RefreshableCredentials  # egress: only a type
from botocore.exceptions import (  # egress: only errors
    BotoCoreError,
    ClientError,
    NoCredentialsError,
)

from . import outside
from .artifacts import name_at, path_of
from .errors import NotAvailableError
from .settings import ServerSettings

PART = 64 * 1024 * 1024
"""Files above this size go up in parts. S3 takes at most 10,000 parts, so this allows 640 GB for one file:
https://docs.aws.amazon.com/AmazonS3/latest/userguide/qfacts.html"""
READ_AHEAD = 1024 * 1024


class StorageUnreachableError(NotAvailableError):
    """The storage of a team server does not answer, or refuses."""

    code = "core.storage_unreachable"
    title = "The object storage cannot be used"

    def __init__(self, reason: str) -> None:
        super().__init__(
            f"The object storage of the server cannot be used: {reason}",
            next_step="Check the storage settings of the Helm chart, the keys, and the network of the cluster.",
        )


class StorageFullError(NotAvailableError):
    """The storage takes no more."""

    code = "core.storage_full"
    status = 507
    title = "The object storage is full"

    def __init__(self) -> None:
        super().__init__(
            "The object storage of the server has no room left, or has reached its limit.",
            next_step="Give the bucket more room.",
        )


def says_full(status: int | None, code: str) -> bool:
    """Say whether this answer means that there is no room. Amazon has no such answer. Other storage servers use
    HTTP 507 or a code of their own, such as `QuotaExceeded`. See docs/decisions/E02.3.md."""
    return status == 507 or "quota" in code.lower() or "storagefull" in code.lower()


def open_bucket(server: ServerSettings) -> RemoteStore:
    """Return the storage of a team server. It connects with the first call."""
    if server.bucket.kind == "azure":
        from .azure_storage import AzureStore  # slow to load

        return AzureStore(server)
    return ObjectStore(_Client(server), server.bucket.name, server.bucket.prefix)


class RemoteStore(ABC):
    """What both kinds of storage have in common. The files of one workspace, below a prefix."""

    def __init__(self, bucket: str, prefix: str) -> None:
        self._bucket = bucket
        self._prefix = prefix.strip("/") + "/"

    def _key(self, name: str) -> str:
        return f"{self._prefix}{path_of(name)}"

    def _name(self, key: str) -> str | None:
        """The opposite of `_key`. None for something that others keep in the same bucket."""
        path = key.removeprefix(self._prefix)
        folder, _, last = path.rpartition("/")
        return name_at(path) or (last if folder == last[:2] else None)

    @abstractmethod
    def add(self, file: Path, name: str) -> None:
        """Move a finished file into the storage. Others see it only when all of it has arrived."""

    @abstractmethod
    def open(self, name: str) -> BinaryIO:
        """Return a file that loads what is read, from any place."""

    def read(self, name: str) -> bytes:
        """Return all of a small file. Raises `FileNotFoundError`."""
        with self.open(name) as file:
            return file.read()

    @abstractmethod
    def size(self, name: str) -> int | None:
        """Return the size as it is stored, or None when the content is not there."""

    @abstractmethod
    def delete(self, name: str) -> None:
        """Remove the content. It is fine when it is not there."""

    @abstractmethod
    def listed(self) -> Iterator[tuple[str, datetime]]:
        """Yield every name that is there, and when it was added."""

    @abstractmethod
    def explained(self) -> AbstractContextManager[None]:
        """Turn each error into `StorageUnreachableError` or `StorageFullError`, except a file that is not there."""

    @abstractmethod
    def _look(self) -> None:
        """Ask for the names of the files, at most one."""

    def check(self) -> None:
        """Raise `StorageUnreachableError` when the storage does not answer, or refuses to list the files."""
        with self.explained():
            self._look()

    def try_out(self) -> None:
        """Write a small file, find it, read it and delete it. Raises `StorageUnreachableError`."""
        content = b"Nx FineTuningApp looks whether it can use this storage."
        digest = hashlib.sha256(content).hexdigest()
        with self.explained(), TemporaryDirectory() as folder:
            file = Path(folder, "try-out")
            file.write_bytes(content)
            self.add(file, digest)
            try:
                with self.open(digest) as stored:
                    same = stored.read() == content
                listed = any(found == digest for found, _ in self.listed())
            finally:
                self.delete(digest)
        if not same or not listed:
            raise StorageUnreachableError("a file that was written did not come back.")


class _Client:
    """The client of botocore. It is made with the first call, and each call is declared, so that it may connect."""

    def __init__(self, server: ServerSettings) -> None:
        self._server = server
        self._lock = threading.Lock()
        self._client: Any = None
        self._session = botocore.session.get_session()
        self._session.set_config_variable("region", server.bucket.region)
        # Every pod of a node has the rights of that node, so they say nothing about this server.
        self._session.get_component("credential_provider").remove("iam-role")

    def __getattr__(self, name: str) -> Any:
        def call(**arguments: Any) -> Any:
            client = self._ready()
            with outside.connecting(_host(client)):
                return getattr(client, name)(**arguments)

        return call

    def _ready(self) -> Any:
        """Return the client, with keys that are still valid."""
        with self._lock:
            if self._client is None or self._keys_end():
                with outside.connecting(self._lender) if self._lender else nullcontext():
                    self._client = self._client or self._make()
                    if self._lender and (keys := self._session.get_credentials()):
                        keys.get_frozen_credentials()
            return self._client

    def _keys_end(self) -> bool:
        if not self._lender:
            return False
        keys = self._session.get_credentials()
        return isinstance(keys, RefreshableCredentials) and keys.refresh_needed()

    @cached_property
    def _lender(self) -> str:
        """The service of the cloud that lends keys to the pod for some hours, or nothing. The cloud sets these
        variables: https://docs.aws.amazon.com/sdkref/latest/guide/standardized-credentials.html"""
        if self._server.bucket.access_key:
            return ""
        if address := os.environ.get("AWS_CONTAINER_CREDENTIALS_FULL_URI"):
            return urlsplit(address).hostname or ""
        if os.environ.get("AWS_WEB_IDENTITY_TOKEN_FILE"):
            return _host(
                self._session.create_client("sts", config=Config(signature_version=UNSIGNED))
            )
        return ""

    def _make(self) -> Any:
        bucket = self._server.bucket
        return self._session.create_client(
            "s3",
            endpoint_url=bucket.endpoint,
            aws_access_key_id=bucket.access_key,
            aws_secret_access_key=bucket.secret_key,
            verify=str(self._server.ca_file) if self._server.ca_file else None,
            config=Config(
                connect_timeout=5,
                read_timeout=60,
                retries={"total_max_attempts": 3, "mode": "standard"},
                # The name of the bucket stays out of the name of the computer, so that one address is enough.
                s3={"addressing_style": "path"},
                # Not every storage knows the newer checksums. The digest of a file is checked by the app itself.
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )


def _host(client: Any) -> str:
    return urlsplit(client.meta.endpoint_url).hostname or ""


class ObjectStore(RemoteStore):
    """A bucket that speaks the S3 protocol."""

    def __init__(self, client: Any, bucket: str, prefix: str) -> None:
        super().__init__(bucket, prefix)
        self._client = client

    def _where(self, name: str) -> dict[str, str]:
        return {"Bucket": self._bucket, "Key": self._key(name)}

    def add(self, file: Path, name: str) -> None:
        where = self._where(name)
        size = file.stat().st_size
        with file.open("rb") as content:
            if size <= PART:
                self._client.put_object(**where, Body=content)
            else:
                self._add_in_parts(where, content)
        file.unlink()

    def _add_in_parts(self, where: dict[str, str], content: BinaryIO) -> None:
        upload = {
            **where,
            "UploadId": self._client.create_multipart_upload(**where)["UploadId"],
        }
        try:
            parts: list[dict[str, object]] = []
            while block := content.read(PART):
                number = len(parts) + 1
                answer = self._client.upload_part(**upload, PartNumber=number, Body=block)
                parts.append({"PartNumber": number, "ETag": answer["ETag"]})
            self._client.complete_multipart_upload(**upload, MultipartUpload={"Parts": parts})
        except BaseException:
            self._client.abort_multipart_upload(**upload)
            raise

    def open(self, name: str) -> BinaryIO:
        size = self.size(name)
        if size is None:
            raise FileNotFoundError(name)
        reader = _ObjectReader(self._client, self._where(name), size)
        return cast(BinaryIO, io.BufferedReader(reader, READ_AHEAD))

    def read(self, name: str) -> bytes:
        try:
            return bytes(self._client.get_object(**self._where(name))["Body"].read())
        except ClientError as error:
            if error.response["Error"].get("Code") == "NoSuchKey":
                raise FileNotFoundError(name) from None
            raise

    def size(self, name: str) -> int | None:
        try:
            return int(self._client.head_object(**self._where(name))["ContentLength"])
        except ClientError as error:
            if error.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                return None
            raise

    def delete(self, name: str) -> None:
        self._client.delete_object(**self._where(name))

    def listed(self) -> Iterator[tuple[str, datetime]]:
        where = {"Bucket": self._bucket, "Prefix": self._prefix}
        more: dict[str, str] = {}
        while True:
            page = self._client.list_objects_v2(**where, **more)
            for item in page.get("Contents", ()):
                if name := self._name(item["Key"]):
                    yield name, item["LastModified"]
            if not page.get("IsTruncated"):
                return
            more = {"ContinuationToken": page["NextContinuationToken"]}

    def _look(self) -> None:
        self._client.list_objects_v2(Bucket=self._bucket, Prefix=self._prefix, MaxKeys=1)

    @contextmanager
    def explained(self) -> Iterator[None]:
        try:
            yield
        except NoCredentialsError:
            raise StorageUnreachableError(
                "no keys are set, and the pod has no right of its own."
            ) from None
        except FileNotFoundError:
            raise
        except ClientError as error:
            status = error.response["ResponseMetadata"]["HTTPStatusCode"]
            if says_full(status, str(error.response.get("Error", {}).get("Code"))):
                raise StorageFullError from error
            if status == 404:
                raise StorageUnreachableError(f"it has no bucket “{self._bucket}”.") from error
            raise StorageUnreachableError(f"it refuses the request (HTTP {status}).") from error
        except (BotoCoreError, OSError) as error:
            asked = getattr(error, "kwargs", {}).get("endpoint_url")
            who = f" from {urlsplit(asked).hostname}" if asked else ""
            raise StorageUnreachableError(f"no answer{who} ({type(error).__name__}).") from error


class _ObjectReader(io.RawIOBase):
    """Reads an object front to back in one request, and starts a new one after a jump."""

    def __init__(self, client: Any, where: dict[str, str], size: int) -> None:
        self._client = client
        self._where = where
        self._size = size
        self._place = 0
        self._body: Any = None

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._place

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        start = {io.SEEK_SET: 0, io.SEEK_CUR: self._place, io.SEEK_END: self._size}[whence]
        place = start + offset
        if place < 0:
            raise ValueError("a file has no place before its start")
        if place != self._place:
            self._place = place
            self._drop()
        return place

    def readinto(self, buffer: memoryview) -> int:  # type: ignore[override]
        if self._place >= self._size:
            return 0
        if self._body is None:
            answer = self._client.get_object(**self._where, Range=f"bytes={self._place}-")
            self._body = answer["Body"]
        block = self._body.read(len(buffer))
        buffer[: len(block)] = block
        self._place += len(block)
        return len(block)

    def _drop(self) -> None:
        if self._body is not None:
            self._body.close()
            self._body = None

    def close(self) -> None:
        self._drop()
        super().close()

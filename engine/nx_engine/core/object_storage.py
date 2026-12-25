"""Keeps files in S3-compatible object storage, for the team server (R2). Same calls as a folder."""

from __future__ import annotations

import hashlib
import io
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO, cast
from urllib.parse import urlsplit

import botocore.session  # egress: only the storage that the admin of the server names, see `outside.py`
from botocore.config import Config  # egress: only settings
from botocore.exceptions import (  # egress: only errors
    BotoCoreError,
    ClientError,
    NoCredentialsError,
)

from . import outside
from .errors import NotAvailableError
from .settings import ServerSettings

PART = 64 * 1024 * 1024
"""Files above this size go up in parts. S3 takes at most 10,000 parts, so this allows 640 GB for one file:
https://docs.aws.amazon.com/AmazonS3/latest/userguide/qfacts.html"""
READ_AHEAD = 1024 * 1024
NOTHING = "0" * 64
"""A digest that no file has."""


class StorageUnreachableError(NotAvailableError):
    """The storage of a team server does not answer, or refuses."""

    code = "core.storage_unreachable"
    title = "The object storage cannot be used"

    def __init__(self, reason: str) -> None:
        super().__init__(
            f"The object storage of the server cannot be used: {reason}",
            next_step="Check the storage settings of the Helm chart, the keys, and the network of the cluster.",
        )


def open_bucket(server: ServerSettings) -> ObjectStore:
    """Return the storage of a team server. It connects with the first call."""
    bucket = server.bucket
    client = botocore.session.get_session().create_client(
        "s3",
        region_name=bucket.region,
        endpoint_url=bucket.endpoint,
        aws_access_key_id=bucket.access_key,
        aws_secret_access_key=bucket.secret_key,
        verify=str(server.ca_file) if server.ca_file else None,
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
    return ObjectStore(_Declared(client), bucket.name, bucket.prefix)


class _Declared:
    """Declares each call of the client, so that it may connect."""

    def __init__(self, client: Any) -> None:
        self._client = client
        self._host = urlsplit(client.meta.endpoint_url).hostname or ""

    def __getattr__(self, name: str) -> Any:
        method = getattr(self._client, name)

        def call(**arguments: Any) -> Any:
            with outside.connecting(self._host):
                return method(**arguments)

        return call


class ObjectStore:
    """The files of one workspace in a bucket, below a prefix."""

    def __init__(self, client: Any, bucket: str, prefix: str) -> None:
        self._client = client
        self._bucket = bucket
        self._prefix = prefix.strip("/") + "/"

    def _where(self, digest: str) -> dict[str, str]:
        return {"Bucket": self._bucket, "Key": f"{self._prefix}{digest[:2]}/{digest}"}

    def add(self, file: Path, digest: str) -> None:
        """Upload a finished file. S3 shows an object only when all of it has arrived."""
        where = self._where(digest)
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

    def open(self, digest: str) -> BinaryIO:
        """Return a file that loads what is read, from any place."""
        size = self.size(digest)
        if size is None:
            raise FileNotFoundError(digest)
        reader = _ObjectReader(self._client, self._where(digest), size)
        return cast(BinaryIO, io.BufferedReader(reader, READ_AHEAD))

    def size(self, digest: str) -> int | None:
        """Return the size as it is stored, or None when the content is not there."""
        try:
            return int(self._client.head_object(**self._where(digest))["ContentLength"])
        except ClientError as error:
            if error.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                return None
            raise

    def delete(self, digest: str) -> None:
        """Remove the content. It is fine when it is not there."""
        self._client.delete_object(**self._where(digest))

    def listed(self) -> Iterator[tuple[str, datetime]]:
        """Yield every digest that is there, and when it was added."""
        where = {"Bucket": self._bucket, "Prefix": self._prefix}
        more: dict[str, str] = {}
        while True:
            page = self._client.list_objects_v2(**where, **more)
            for item in page.get("Contents", ()):
                yield item["Key"].rpartition("/")[2], item["LastModified"]
            if not page.get("IsTruncated"):
                return
            more = {"ContinuationToken": page["NextContinuationToken"]}

    def check(self) -> None:
        """Raise `StorageUnreachableError` when the storage does not answer, or refuses to look for a file."""
        with self._explained():
            self.size(NOTHING)

    def try_out(self) -> None:
        """Write a small file, find it, read it and delete it. Raises `StorageUnreachableError`."""
        content = b"Nx FineTuningApp looks whether it can use this storage."
        digest = hashlib.sha256(content).hexdigest()
        with self._explained():
            self._client.put_object(**self._where(digest), Body=content)
            try:
                with self.open(digest) as file:
                    same = file.read() == content
                listed = any(found == digest for found, _ in self.listed())
            finally:
                self.delete(digest)
        if not same or not listed:
            raise StorageUnreachableError("a file that was written did not come back.")

    @contextmanager
    def _explained(self) -> Iterator[None]:
        try:
            yield
        except NoCredentialsError:
            raise StorageUnreachableError(
                "no keys are set, and the pod has no right of its own."
            ) from None
        except ClientError as error:
            status = error.response["ResponseMetadata"]["HTTPStatusCode"]
            raise StorageUnreachableError(f"it refuses the request (HTTP {status}).") from error
        except (BotoCoreError, OSError) as error:
            raise StorageUnreachableError(f"no answer ({type(error).__name__}).") from error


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

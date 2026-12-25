"""The files of one copy in a bucket of the customer.

Amazon S3 compares each part with its SHA-256 while it arrives, and keeps a digest beside the
file. The app remembers this digest, so it sees later whether somebody has changed the file, and
does not have to load it for that.
https://docs.aws.amazon.com/AmazonS3/latest/userguide/checking-object-integrity.html
"""

from __future__ import annotations

import hashlib
import logging
from base64 import b64encode
from collections.abc import Sequence
from typing import Any

from nx_engine.modules.serving.outside.aws import Aws
from nx_engine.modules.serving.outside.base import (
    Cancelled,
    Copy,
    PackageFile,
    PlaceError,
    PlaceRightsError,
    Sent,
    SentFile,
    StoppedError,
)

log = logging.getLogger(__name__)

PART = 64 * 1024 * 1024
"""A larger file goes in parts of this size. At most 10,000 of them are allowed, which is enough
for 640 GB."""
ONCE = 1000
"""So many files can be deleted with one request."""


class Folder:
    """`<bucket>/<folder>/<name of the copy>/`."""

    def __init__(self, aws: Aws, bucket: str, folder: str, name: str) -> None:
        self._aws = aws
        self._bucket = bucket
        self.prefix = f"{folder}/{name}/"

    @property
    def address(self) -> str:
        return f"s3://{self._bucket}/{self.prefix}"

    def _call(self, call: str, what: str | None = None, **more: Any) -> Any:
        what = what or f"The bucket “{self._bucket}”"
        return self._aws.call("s3", call, what, Bucket=self._bucket, **more)

    def exists(self) -> None:
        """Raises PlaceError when the bucket cannot be read."""
        self._call("list_objects_v2", Prefix=self.prefix, MaxKeys=1)

    # --- sending ---

    def send(
        self, copy: Copy, files: Sequence[PackageFile], sent: Sent, is_cancelled: Cancelled
    ) -> None:
        """The small files go first, so a missing permission shows before the large ones."""
        for file in sorted(files, key=lambda it: (it.size, it.name)):
            known = copy.files.get(file.name)
            if known and known.sha256 == file.sha256 and self._look(known) is None:
                sent(file.size)
                continue
            mark = (
                self._whole(file, sent, is_cancelled)
                if file.size <= PART
                else self._in_parts(file, sent, is_cancelled)
            )
            copy.files[file.name] = SentFile(
                name=file.name, sha256=file.sha256, size=file.size, mark=mark
            )
            copy.save()

    def _whole(self, file: PackageFile, sent: Sent, is_cancelled: Cancelled) -> str:
        data = b"".join(file.blocks(PART, is_cancelled))
        mark = b64encode(bytes.fromhex(file.sha256)).decode()
        self._call(
            "put_object",
            Key=self.prefix + file.name,
            Body=data,
            ContentLength=len(data),
            ChecksumAlgorithm="SHA256",
            ChecksumSHA256=mark,
        )
        sent(len(data))
        return mark

    def _in_parts(self, file: PackageFile, sent: Sent, is_cancelled: Cancelled) -> str:
        key = self.prefix + file.name
        begun = self._call(
            "create_multipart_upload",
            Key=key,
            ChecksumAlgorithm="SHA256",
            ChecksumType="COMPOSITE",
        )
        upload = {"Key": key, "UploadId": begun["UploadId"]}
        parts: list[dict[str, Any]] = []
        digests = hashlib.sha256()
        try:
            for number, block in enumerate(file.blocks(PART, is_cancelled), start=1):
                digest = hashlib.sha256(block).digest()
                digests.update(digest)
                mark = b64encode(digest).decode()
                answer = self._call(
                    "upload_part",
                    **upload,
                    PartNumber=number,
                    Body=block,
                    ContentLength=len(block),
                    ChecksumSHA256=mark,
                )
                parts.append({"PartNumber": number, "ETag": answer["ETag"], "ChecksumSHA256": mark})
                sent(len(block))
            self._call("complete_multipart_upload", **upload, MultipartUpload={"Parts": parts})
        except (PlaceError, StoppedError):
            self._abort(upload)
            raise
        return f"{b64encode(digests.digest()).decode()}-{len(parts)}"

    def _abort(self, upload: dict[str, Any]) -> str | None:
        """Parts of an upload that did not end cost money too. Returns why they stay."""
        try:
            self._call("abort_multipart_upload", **upload)
        except PlaceError as error:
            if error.code_there != "NoSuchUpload":
                log.warning("Parts of a file stay in a bucket: %s", error.code_there)
                return error.detail
        return None

    # --- comparing ---

    def _look(self, file: SentFile) -> str | None:
        """What is wrong with one file there, or None."""
        try:
            found = self._call(
                "head_object",
                f"“{file.name}” in the bucket “{self._bucket}”",
                Key=self.prefix + file.name,
                ChecksumMode="ENABLED",
            )
        except PlaceError as error:
            if error.code_there in {"404", "NoSuchKey", "NotFound"}:
                return f"“{file.name}” is not there any more."
            raise
        if found["ContentLength"] != file.size:
            return f"“{file.name}” has {found['ContentLength']} bytes there, and not {file.size}."
        if (digest := found.get("ChecksumSHA256")) is None:
            return f"“{file.name}” was replaced: the new file has no SHA-256 digest."
        if digest != file.mark:
            return f"“{file.name}” was changed: its digest is another one."
        return None

    def differences(self, copy: Copy, is_cancelled: Cancelled) -> list[str]:
        found = []
        for file in copy.files.values():
            if is_cancelled():
                raise StoppedError
            if problem := self._look(file):
                found.append(problem)
        for key in self._keys():
            name = key.removeprefix(self.prefix)
            if name not in copy.files:
                found.append(f"“{name}” was added there. It does not belong to this version.")
        return found

    def _keys(self) -> list[str]:
        found: list[str] = []
        more: dict[str, str] = {}
        while True:
            page = self._call("list_objects_v2", Prefix=self.prefix, **more)
            found += [thing["Key"] for thing in page.get("Contents", ())]
            if not page.get("IsTruncated"):
                return found
            more = {"ContinuationToken": page["NextContinuationToken"]}

    # --- removing ---

    def remove(self, copy: Copy) -> list[str]:
        """All files, also their older versions. Returns what is left."""
        left = self._remove()
        if not left:
            copy.files.clear()
            copy.save()
        return left

    def _remove(self) -> list[str]:
        left = self._end_uploads()
        try:
            things = self._versions()
            sees_versions = True
        except PlaceRightsError:
            things = [{"Key": key} for key in self._keys()]
            sees_versions = False
        problems: dict[str, str] = {}
        for first in range(0, len(things), ONCE):
            answer = self._call(
                "delete_objects", Delete={"Objects": things[first : first + ONCE], "Quiet": True}
            )
            for error in answer.get("Errors", ()):
                problems[error["Key"]] = f"{error.get('Code')}: {error.get('Message', '')}".strip(
                    ": "
                )
        still = {it["Key"] for it in self._versions()} if sees_versions else set(self._keys())
        for key in sorted(still | problems.keys()):
            why = problems.get(key, "Amazon does not say why")
            left.append(f"The file s3://{self._bucket}/{key} ({why[:200]}).")
        if things and not sees_versions:
            left.append(
                f"Older versions of the files, if the bucket “{self._bucket}” keeps them. The "
                "account lacks the permission “s3:ListBucketVersions”, so the app cannot see them."
            )
        return left

    def _versions(self) -> list[dict[str, str]]:
        """Each file, and in a bucket that keeps old versions also those, and the marks of files
        that somebody deleted."""
        found: list[dict[str, str]] = []
        more: dict[str, str] = {}
        while True:
            page = self._call("list_object_versions", Prefix=self.prefix, **more)
            for thing in (*page.get("Versions", ()), *page.get("DeleteMarkers", ())):
                version = thing.get("VersionId")
                # Without versions, deleting the file itself needs one permission less.
                is_real = version not in (None, "null")
                found.append({"Key": thing["Key"], **({"VersionId": version} if is_real else {})})
            if not page.get("IsTruncated"):
                return found
            more = {
                "KeyMarker": page["NextKeyMarker"],
                **(
                    {"VersionIdMarker": page["NextVersionIdMarker"]}
                    if page.get("NextVersionIdMarker")
                    else {}
                ),
            }

    def _end_uploads(self) -> list[str]:
        """Parts of files that never arrived as a whole, for example after a power cut."""
        try:
            page = self._call("list_multipart_uploads", Prefix=self.prefix)
        except PlaceRightsError as error:
            return [
                f"Parts of files that did not arrive, if there are any in the bucket "
                f"“{self._bucket}”. The account lacks the permission “{error.permission}”."
            ]
        left = []
        for upload in page.get("Uploads", ()):
            wanted = {"Key": upload["Key"], "UploadId": upload["UploadId"]}
            if why := self._abort(wanted):
                left.append(f"Parts of s3://{self._bucket}/{upload['Key']} ({why})")
        return left

"""Amazon S3, and stores that speak its language, such as MinIO, Ceph and Cloudflare R2.

Three questions are enough: which buckets there are, what a bucket holds, and one file. The
choices and the pages of Amazon behind them are in ``docs/decisions/E08.3.md``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime
from typing import ClassVar
from urllib.parse import quote, unquote_plus
from xml.etree.ElementTree import Element

import httpx

from nx_engine.modules.sources import problems
from nx_engine.modules.sources.connectors.aws import (
    AwsSignIn,
    SigV4Auth,
    endpoint,
    explain_keys,
)
from nx_engine.modules.sources.connectors.base import (
    Access,
    ConnectionProblemError,
    Place,
    PlaceKind,
)
from nx_engine.modules.sources.connectors.objects import (
    ListPage,
    ObjectStore,
    StoredObject,
    encode_key,
    error_of,
    number_of,
    read_xml,
    text_of,
)
from nx_engine.modules.sources.connectors.web import Web
from nx_engine.modules.sources.problems import Problem

SERVICE = "Amazon S3"
OTHER_SERVICE = "The store"
#: Files of these classes have to be brought back first, which takes hours and costs money. The
#: app never asks for that. ``GLACIER_IR`` is not here, because it answers at once.
_ARCHIVES = frozenset({"GLACIER", "DEEP_ARCHIVE"})
_WRONG_REGION = frozenset(
    {
        "PermanentRedirect",
        "TemporaryRedirect",
        "AuthorizationHeaderMalformed",
        "IllegalLocationConstraintException",
    }
)
_NEEDED = re.compile(r"not authorized to perform: ([\w:*-]+)(?: on resource: \"?([^\s\"]+))?")
_BUCKETS_ON_A_PAGE = 1000


class S3Connector(ObjectStore):
    kind: ClassVar[str] = "s3"
    place_kind = PlaceKind.BUCKET

    def __init__(
        self,
        access: Access,
        sign_in: AwsSignIn,
        *,
        region: str,
        address: str | None = None,
        bucket: str = "",
        prefix: str = "",
    ) -> None:
        """``address`` is the one of another store, for example ``https://minio.example:9000``."""
        self.service = OTHER_SERVICE if address else SERVICE
        web = Web(
            access,
            service=self.service,
            auth=SigV4Auth(sign_in, region),
            # Without this, some stores pack the answer, and a file is no longer as it was.
            headers={"Accept-Encoding": "identity"},
        )
        super().__init__(access, web, place=bucket, prefix=prefix)
        amazon = endpoint("s3", region)
        self._sign_in = sign_in
        self._region = region
        self._is_amazon = address is None
        self._partition = amazon.partition
        # The bucket is in the path and not in the name of the computer. Then one address is
        # enough for all buckets of a region, and the user has to allow only that one.
        self._base = (address or f"https://{amazon.host}").rstrip("/")

    def close(self) -> None:
        super().close()
        self._sign_in.close()

    def _page(
        self,
        place: str,
        prefix: str,
        after: str | None,
        *,
        by_folder: bool = False,
        limit: int | None = None,
    ) -> ListPage:
        question = {"list-type": "2", "encoding-type": "url", "prefix": prefix}
        if after is not None:
            question["continuation-token"] = after
        if by_folder:
            question["delimiter"] = "/"
        if limit is not None:
            question["max-keys"] = str(limit)
        # Tells whether somebody already brought an archived file back.
        headers = {"x-amz-optional-object-attributes": "RestoreStatus"} if self._is_amazon else {}
        response = self._web.get(
            f"{self._base}/{quote(place, safe='')}?{_query(question)}", headers=headers
        )
        if not response.is_success:
            raise self._refusal(response, place, prefix)
        found = read_xml(response, self.service)
        if found.tag != "ListBucketResult":
            raise self._ended_too_early()
        is_encoded = text_of(found, "EncodingType") == "url"
        following = text_of(found, "NextContinuationToken")
        if text_of(found, "IsTruncated") == "true" and not following:
            raise self._ended_too_early()
        return ListPage(
            [_as_object(entry, is_encoded) for entry in found.iterfind("Contents")],
            [
                _name(entry, "Prefix", is_encoded)
                for entry in found.iterfind("CommonPrefixes")
                if entry.find("Prefix") is not None
            ],
            following if text_of(found, "IsTruncated") == "true" else None,
        )

    def _address(self, key: str) -> str:
        return f"{self._base}/{quote(self._place, safe='')}/{encode_key(key)}"

    def _all_places(self) -> list[Place]:
        places: list[Place] = []
        after: str | None = None
        while True:
            question = {"max-buckets": str(_BUCKETS_ON_A_PAGE)}
            if after is not None:
                question["continuation-token"] = after
            response = self._web.get(f"{self._base}/?{_query(question)}")
            if not response.is_success:
                raise self._refusal(response, "", "")
            found = read_xml(response, self.service)
            for bucket in found.iterfind("Buckets/Bucket"):
                name, region = text_of(bucket, "Name"), text_of(bucket, "BucketRegion")
                # Each region has its own address, so the source has to know it.
                more = {"region": region} if region and self._is_amazon else {}
                if name:
                    places.append(self._place_line(name, **more))
            following = text_of(found, "ContinuationToken")
            if not following or following == after:
                return places
            after = following

    def _place_settings(self, place: str, prefix: str) -> dict[str, str]:
        return {"bucket": place, "prefix": prefix}

    # When the store says no

    def _problem_of(self, response: httpx.Response, key: str) -> Problem:
        error = error_of(response)
        code = error["Code"]
        if response.status_code == httpx.codes.NOT_FOUND:
            return problems.gone()
        if code == "InvalidObjectState":
            return problems.archived()
        if response.status_code == httpx.codes.FORBIDDEN and explain_keys(code) is None:
            needed = _NEEDED.search(error.get("Message", ""))
            action = needed.group(1) if needed else "s3:GetObject"
            if needed and needed.group(2):
                resource = needed.group(2).rstrip(".")
            else:
                resource = f"{self._arn(self._place)}/{self._prefix}*"
            why = " by its key in AWS KMS" if action.startswith("kms:") else ""
            return problems.no_permission(
                f"read this file, because it is protected{why}" if why else "read this file",
                f"the permission “{action}” on {resource}",
            )
        return problems.refused_by_source(
            f"status {response.status_code}{f', {code}' if code else ''}"
        )

    def _refusal(self, response: httpx.Response, place: str, prefix: str) -> ConnectionProblemError:
        """The store did not answer a question about the bucket, or about all buckets."""
        error = error_of(response)
        code, status = error["Code"], response.status_code
        about_keys = explain_keys(code)
        if about_keys is not None:
            return about_keys
        region = response.headers.get("x-amz-bucket-region") or error.get("Region")
        if code in _WRONG_REGION or (response.is_redirect and region):
            return self._other_region(place, region)
        if code == "NoSuchBucket" or status == httpx.codes.NOT_FOUND:
            return ConnectionProblemError(
                f"{self.service} has no bucket “{place}”.",
                "Check the name, or choose the bucket again.",
                code="place_not_found",
            )
        if status in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            return self._not_allowed(place, prefix)
        said = error.get("Message", "")[:300]
        return ConnectionProblemError(
            f"{self.service} did not answer the question (status {status}"
            f"{f', {code}' if code else ''}). It says: {said or 'nothing more'}",
            "Try again later. If this happens again, show this message to your administrator.",
            code="refused",
        )

    def _other_region(self, place: str, region: str | None) -> ConnectionProblemError:
        there = f"in the region {region}" if region else "in another region"
        do = f"set the region to {region}" if region else "set the region of the bucket"
        return ConnectionProblemError(
            f"The bucket “{place}” is {there}, and this source asks in {self._region}.",
            f"Open the source, choose Change, and {do}.",
            code="other_region",
        )

    def _not_allowed(self, place: str, prefix: str) -> ConnectionProblemError:
        if not place:
            return ConnectionProblemError(
                "The app may not list your buckets. It does not need to.",
                "Open the source, choose Change, and enter the name of the bucket.",
                code="list_not_allowed",
            )
        names = f", for names that start with “{prefix}”" if prefix else ""
        return ConnectionProblemError(
            f"The app may not list the files in the bucket “{place}”.",
            f"Ask the owner of the bucket for the permission “s3:ListBucket” on "
            f"{self._arn(place)}{names}. The guide of this source has a policy to copy.",
            code="not_allowed",
        )

    def _arn(self, bucket: str) -> str:
        return f"arn:{self._partition}:s3:::{bucket}"


def _as_object(entry: Element, is_encoded: bool) -> StoredObject:
    stored_as = text_of(entry, "StorageClass")
    is_back = text_of(entry, "RestoreStatus/RestoreExpiryDate") is not None
    is_archived = stored_as in _ARCHIVES and not is_back
    return StoredObject(
        key=_name(entry, "Key", is_encoded),
        size=number_of(entry, "Size"),
        version=text_of(entry, "ETag"),
        modified_at=_time(text_of(entry, "LastModified")),
        problem=problems.archived() if is_archived else None,
    )


def _name(entry: Element, tag: str, is_encoded: bool) -> str:
    text = text_of(entry, tag) or ""
    return unquote_plus(text) if is_encoded else text


def _query(values: Mapping[str, str]) -> str:
    """In the form that the signature needs: a space is ``%20`` and never ``+``."""
    return "&".join(
        f"{quote(name, safe='')}={quote(text, safe='')}" for name, text in values.items()
    )


def _time(text: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(text) if text else None
    except ValueError:
        return None

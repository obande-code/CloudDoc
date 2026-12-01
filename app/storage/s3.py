"""S3-compatible object storage.

Documents uploaded through the presigned flow never pass through the API process: the client POSTs
the bytes straight to the bucket, and the API only signs a policy for one key, one content type and
an exact byte range for a short window. Reads used for verification are bounded by the configured
upload limit. Every boto3 failure is translated into the API error envelope so callers never see a
raw SDK traceback.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.core.clock import utcnow
from app.core.config import Settings
from app.core.errors import AppError

logger = logging.getLogger(__name__)

_MISSING_CODES = frozenset({"404", "NoSuchKey", "NotFound"})


@dataclass(frozen=True, slots=True)
class StoredObject:
    size_bytes: int
    content_type: str
    etag: str | None


@dataclass(frozen=True, slots=True)
class PresignedUrl:
    url: str
    expires_at: datetime
    headers: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PresignedPost:
    url: str
    fields: dict[str, str]
    expires_at: datetime


class S3Storage:
    """The small set of S3 operations CloudDoc needs, with stable error mapping."""

    def __init__(
        self,
        *,
        client: Any,
        presign_client: Any | None = None,
        bucket: str,
        upload_ttl_seconds: int,
        download_ttl_seconds: int,
    ) -> None:
        self._client = client
        # Signing is offline, so URLs can be signed for the public host even when the API talks to
        # the object store over an internal network name.
        self._presign_client = presign_client or client
        self.bucket = bucket
        self.upload_ttl_seconds = upload_ttl_seconds
        self.download_ttl_seconds = download_ttl_seconds

    @classmethod
    def from_settings(cls, settings: Settings) -> S3Storage | None:
        """Build a client, or ``None`` when no bucket is configured."""

        if not settings.s3_bucket:
            return None

        session = boto3.session.Session(
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            region_name=settings.s3_region,
        )

        def build(endpoint_url: str | None) -> Any:
            return session.client(
                "s3",
                endpoint_url=endpoint_url or None,
                config=Config(
                    signature_version="s3v4",
                    # MinIO/Silo cannot serve virtual-hosted style buckets.
                    s3={"addressing_style": "path" if settings.s3_force_path_style else "auto"},
                    retries={"max_attempts": 3, "mode": "standard"},
                    connect_timeout=3,
                    read_timeout=30,
                ),
            )

        public_endpoint = settings.s3_public_endpoint_url
        return cls(
            client=build(settings.s3_endpoint_url),
            presign_client=build(public_endpoint) if public_endpoint else None,
            bucket=settings.s3_bucket,
            upload_ttl_seconds=settings.s3_upload_url_ttl_seconds,
            download_ttl_seconds=settings.s3_download_url_ttl_seconds,
        )

    # -- presigning -------------------------------------------------------------------------

    def presign_post(
        self, *, key: str, content_type: str, content_length: int
    ) -> PresignedPost:
        """Sign a multipart POST policy for one key, media type and exact byte length.

        A presigned PUT does not sign `Content-Length`, so a client could upload far more than
        it declared. The POST policy carries `content-length-range` with min == max plus an exact
        `Content-Type` condition, and the storage server rejects anything else before storing it.
        """

        try:
            post = self._presign_client.generate_presigned_post(
                self.bucket,
                key,
                Fields={"Content-Type": content_type},
                Conditions=[
                    {"Content-Type": content_type},
                    ["content-length-range", content_length, content_length],
                ],
                ExpiresIn=self.upload_ttl_seconds,
            )
        except BotoCoreError as exc:
            raise self._fail(exc, "presign-post") from exc

        return PresignedPost(
            url=str(post["url"]),
            fields={str(name): str(value) for name, value in post["fields"].items()},
            expires_at=self._expiry(self.upload_ttl_seconds),
        )

    def presign_get(
        self,
        *,
        key: str,
        content_disposition: str | None = None,
        content_type: str | None = None,
    ) -> PresignedUrl:
        params: dict[str, Any] = {"Bucket": self.bucket, "Key": key}
        if content_disposition:
            params["ResponseContentDisposition"] = content_disposition
        if content_type:
            params["ResponseContentType"] = content_type
        url = self._presign("get_object", params, self.download_ttl_seconds)
        return PresignedUrl(url=url, expires_at=self._expiry(self.download_ttl_seconds))

    # -- object operations ------------------------------------------------------------------

    def head(self, key: str) -> StoredObject | None:
        try:
            response = self._client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if self._is_missing(exc):
                return None
            raise self._fail(exc, "head") from exc
        except BotoCoreError as exc:
            raise self._fail(exc, "head") from exc

        etag = str(response.get("ETag") or "").strip('"') or None
        return StoredObject(
            size_bytes=int(response.get("ContentLength") or 0),
            content_type=str(response.get("ContentType") or ""),
            etag=etag,
        )

    def read(self, key: str, *, limit: int) -> bytes:
        """Read at most ``limit`` bytes; anything larger is rejected before buffering it all."""

        try:
            response = self._client.get_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if self._is_missing(exc):
                raise AppError("OBJECT_MISSING", "The uploaded object could not be found.") from exc
            raise self._fail(exc, "get") from exc
        except BotoCoreError as exc:
            raise self._fail(exc, "get") from exc

        body = response["Body"]
        try:
            payload = body.read(limit + 1)
        finally:
            body.close()

        if len(payload) > limit:
            raise AppError(
                "FILE_TOO_LARGE",
                "The stored object exceeds the upload size limit.",
                details={"limit_bytes": limit},
            )
        return payload

    def delete(self, key: str) -> None:
        """Delete one object. Deleting a missing key is a no-op, so retries are safe."""

        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if self._is_missing(exc):
                return
            raise self._fail(exc, "delete") from exc
        except BotoCoreError as exc:
            raise self._fail(exc, "delete") from exc

    def close(self) -> None:
        clients = [self._client]
        if self._presign_client is not self._client:
            clients.append(self._presign_client)
        for client in clients:
            close = getattr(client, "close", None)
            if callable(close):
                close()

    # -- internals --------------------------------------------------------------------------

    def _expiry(self, ttl_seconds: int) -> datetime:
        return utcnow() + timedelta(seconds=ttl_seconds)

    def _presign(self, operation: str, params: dict[str, Any], ttl_seconds: int) -> str:
        try:
            return self._presign_client.generate_presigned_url(
                operation, Params=params, ExpiresIn=ttl_seconds
            )
        except BotoCoreError as exc:
            raise self._fail(exc, operation) from exc

    @staticmethod
    def _is_missing(exc: ClientError) -> bool:
        code = str(exc.response.get("Error", {}).get("Code"))
        status = exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        return code in _MISSING_CODES or status == 404

    @staticmethod
    def _fail(exc: Exception, action: str) -> AppError:
        logger.warning("Object storage %s failed: %s", action, exc)
        return AppError(
            "STORAGE_UNAVAILABLE",
            "Object storage is unavailable; retry shortly.",
        )

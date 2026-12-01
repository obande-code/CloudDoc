"""Ingest validation: size, media type, magic bytes, filename and checksum.

These are the synchronous structural checks of FR-VALID-01/02. Each rejection carries a stable
reason code from the error registry so clients can branch on it.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from app.core.errors import AppError

ZIP_MIME_TYPES = frozenset(
    {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }
)
TEXT_MIME_TYPES = frozenset({"text/plain", "text/csv"})
STRICT_MIME_TYPES = frozenset({"application/pdf", "image/png", "image/jpeg"})

_MAGIC_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
)
_ZIP_SIGNATURE = b"PK\x03\x04"
_HEX_SHA256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class ValidatedUpload:
    content: bytes
    filename: str
    mime_type: str
    checksum: str
    size_bytes: int
    detected_mime: str | None
    declared_mime: str
    checks: list[dict[str, Any]]


def normalize_mime(value: str | None) -> str:
    return (value or "").split(";", 1)[0].strip().lower()


def sniff_mime(content: bytes) -> str | None:
    for signature, mime_type in _MAGIC_SIGNATURES:
        if content.startswith(signature):
            return mime_type
    if content.startswith(_ZIP_SIGNATURE):
        return "application/zip"

    sample = content[:2048]
    if not sample or b"\x00" in sample:
        return None
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return "text/plain"


def sanitize_filename(raw: str | None) -> str:
    if raw is None or not raw.strip():
        raise AppError(
            "FILE_REQUIRED",
            "A file part named 'file' with a filename is required.",
            field="file",
        )
    name = PurePosixPath(raw.replace("\\", "/")).name.strip()
    if name in {"", ".", ".."}:
        raise AppError("INVALID_FILENAME", "The file name is not valid.", field="file")
    if len(name) > 255:
        raise AppError(
            "INVALID_FILENAME",
            "File names must be 255 characters or fewer.",
            field="file",
        )
    return name


def compatible_mime(declared: str, detected: str | None) -> bool:
    """Whether sniffed bytes are consistent with the declared media type."""

    if declared == detected:
        return True
    if declared in ZIP_MIME_TYPES:
        return detected == "application/zip"
    if declared in TEXT_MIME_TYPES:
        return detected in (None, "text/plain")
    return False


def validate_upload(
    *,
    raw_filename: str | None,
    declared_mime: str | None,
    content: bytes,
    client_checksum: str | None,
    max_bytes: int,
    allowed_mime_types: tuple[str, ...],
) -> ValidatedUpload:
    filename = sanitize_filename(raw_filename)

    if not content:
        raise AppError("EMPTY_FILE", "The uploaded file is empty.", field="file")

    if len(content) > max_bytes:
        raise AppError(
            "FILE_TOO_LARGE",
            f"File exceeds the {max_bytes // (1024 * 1024) or 1} MB limit.",
            field="file",
            details={"limit_bytes": max_bytes, "received_bytes": len(content)},
        )

    allowed = set(allowed_mime_types)
    declared = normalize_mime(declared_mime)
    detected = sniff_mime(content)

    if declared in allowed:
        mime_type = declared
        if not compatible_mime(declared, detected):
            raise AppError(
                "MIME_MISMATCH",
                f"File content does not match the declared type '{declared}'.",
                field="file",
                details={"declared": declared, "detected": detected},
            )
    elif detected in allowed:
        mime_type = detected
    else:
        raise AppError(
            "UNSUPPORTED_MEDIA_TYPE",
            "The file type is not supported.",
            field="file",
            details={
                "declared": declared or None,
                "detected": detected,
                "allowed": sorted(allowed),
            },
        )

    digest = hashlib.sha256(content).hexdigest()
    checksum = f"sha256:{digest}"

    if client_checksum:
        supplied = client_checksum.strip().lower()
        if supplied.startswith("sha256:"):
            supplied = supplied[len("sha256:") :]
        if not _HEX_SHA256.fullmatch(supplied):
            raise AppError(
                "CHECKSUM_MISMATCH",
                "X-Content-SHA256 must be a SHA-256 hex digest.",
                field="X-Content-SHA256",
                details={"declared": client_checksum},
            )
        if not hmac.compare_digest(supplied, digest):
            raise AppError(
                "CHECKSUM_MISMATCH",
                "X-Content-SHA256 does not match the uploaded bytes.",
                field="X-Content-SHA256",
                details={"declared": client_checksum, "computed": checksum},
            )

    checks: list[dict[str, Any]] = [
        {
            "rule": "file.present",
            "outcome": "pass",
            "reason_code": None,
            "observed": {"filename": filename},
        },
        {
            "rule": "file.size",
            "outcome": "pass",
            "reason_code": None,
            "observed": {"bytes": len(content), "limit_bytes": max_bytes},
        },
        {
            "rule": "file.mime_type",
            "outcome": "pass",
            "reason_code": None,
            "observed": {"declared": declared or None, "detected": detected},
        },
        {
            "rule": "file.checksum",
            "outcome": "pass",
            "reason_code": None,
            "observed": {
                "algorithm": "sha256",
                "value": checksum,
                "client_supplied": bool(client_checksum),
            },
        },
    ]

    return ValidatedUpload(
        content=content,
        filename=filename,
        mime_type=mime_type,
        checksum=checksum,
        size_bytes=len(content),
        detected_mime=detected,
        declared_mime=declared,
        checks=checks,
    )

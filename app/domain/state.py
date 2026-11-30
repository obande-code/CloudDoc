"""Document lifecycle state machine.

The eight states and the allowed transitions are fixed by FR-STAT-01 and FR-STAT-02. Status is
never assigned directly by an endpoint; it changes only through the transition helper in
``app.services.documents``, which also appends the audit event.
"""

from __future__ import annotations

from typing import Literal

from app.core.errors import AppError

DocumentStatus = Literal[
    "uploaded",
    "validating",
    "queued",
    "processing",
    "valid",
    "invalid",
    "failed",
    "archived",
]

DOCUMENT_STATES: tuple[DocumentStatus, ...] = (
    "uploaded",
    "validating",
    "queued",
    "processing",
    "valid",
    "invalid",
    "failed",
    "archived",
)

TERMINAL_STATES: frozenset[str] = frozenset({"valid", "invalid", "failed", "archived"})
REPROCESSABLE_STATES: frozenset[str] = frozenset({"failed", "invalid"})

ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    "uploaded": frozenset({"validating"}),
    "validating": frozenset({"invalid", "queued"}),
    "queued": frozenset({"processing"}),
    "processing": frozenset({"valid", "invalid", "failed", "queued"}),
    "valid": frozenset({"archived"}),
    "invalid": frozenset({"queued", "archived"}),
    "failed": frozenset({"queued", "archived"}),
    "archived": frozenset(),
}


def ensure_transition(current: str, target: str) -> None:
    """Raise ``INVALID_STATE`` unless ``current -> target`` is a legal transition."""

    if target not in ALLOWED_TRANSITIONS.get(current, frozenset()):
        raise AppError(
            "INVALID_STATE",
            f"Cannot move a document from '{current}' to '{target}'.",
            details={"from": current, "to": target},
        )

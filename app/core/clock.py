"""Time source.

Timestamps are always timezone-aware UTC. Keeping one helper makes the convention obvious and
easy to fake in tests.
"""

from __future__ import annotations

from datetime import UTC, datetime


def utcnow() -> datetime:
    return datetime.now(UTC)

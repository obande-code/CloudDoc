"""Offset pagination shared by every list endpoint.

The envelope is ``{count, next, previous, results}`` as specified in
``docs/api-capabilities.md`` §2.4.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Annotated, Any, TypeVar

from fastapi import Query, Request

from app.core.config import Settings
from app.core.errors import AppError

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class PageParams:
    page: int
    page_size: int | None


def page_params(
    page: Annotated[int, Query(ge=1, description="1-based page number.")] = 1,
    page_size: Annotated[
        int | None,
        Query(ge=1, description="Items per page; defaults to the server default (25)."),
    ] = None,
) -> PageParams:
    return PageParams(page=page, page_size=page_size)


def paginate(
    items: Sequence[T],
    *,
    params: PageParams,
    request: Request,
    settings: Settings,
) -> dict[str, Any]:
    page_size = params.page_size or settings.default_page_size
    if page_size > settings.max_page_size:
        raise AppError(
            "INVALID_FILTER",
            f"page_size must be at most {settings.max_page_size}.",
            field="page_size",
            details={"max_page_size": settings.max_page_size},
        )

    count = len(items)
    start = (params.page - 1) * page_size

    def page_url(page: int) -> str:
        return str(request.url.include_query_params(page=page, page_size=page_size))

    return {
        "count": count,
        "next": page_url(params.page + 1) if start + page_size < count else None,
        "previous": page_url(params.page - 1) if params.page > 1 else None,
        "results": list(items[start : start + page_size]),
    }

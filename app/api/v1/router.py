"""API v1 router.

Adding v2 means creating ``app/api/v2`` and mounting it beside this one in ``create_app``; no
endpoint module needs to know about the version prefix.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.endpoints import auth, documents, projects

api_router = APIRouter()
api_router.include_router(auth.router)
api_router.include_router(projects.router)
api_router.include_router(documents.router)
api_router.include_router(documents.documents_router)

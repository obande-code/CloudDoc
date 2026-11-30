"""Project and membership endpoints."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response

from app.api.deps import CurrentUser, PageParamsDep, SessionDep, SettingsDep
from app.core.pagination import paginate
from app.schemas.common import COMMON_ERROR_RESPONSES, ErrorEnvelope, Page
from app.schemas.project import (
    ArchiveRequest,
    MemberAdd,
    MemberOut,
    MemberUpdate,
    ProjectCreate,
    ProjectOut,
    ProjectUpdate,
)
from app.services import projects as project_service

router = APIRouter(
    prefix="/projects",
    tags=["Projects"],
    responses=COMMON_ERROR_RESPONSES,
)


@router.get(
    "",
    response_model=Page[ProjectOut],
    summary="List projects",
    description=(
        "Projects the caller is a member of, newest first. Platform admins see every project; "
        "their `role` is null where they are not a member."
    ),
)
def list_projects(
    request: Request,
    user: CurrentUser,
    session: SessionDep,
    params: PageParamsDep,
    settings: SettingsDep,
) -> Any:
    results = [
        project_service.project_to_out(session, project, role)
        for project, role in project_service.list_projects_for_user(session, user)
    ]
    return paginate(results, params=params, request=request, settings=settings)


@router.post(
    "",
    status_code=201,
    response_model=ProjectOut,
    summary="Create a project",
    description="The caller becomes the project's first `owner`.",
    responses={409: {"model": ErrorEnvelope, "description": "Project name already used"}},
)
def create_project(
    payload: ProjectCreate, user: CurrentUser, session: SessionDep
) -> ProjectOut:
    return project_service.create_project(session, user, payload)


@router.get("/{project_id}", response_model=ProjectOut, summary="Read a project")
def get_project(project_id: str, user: CurrentUser, session: SessionDep) -> ProjectOut:
    return project_service.get_project(session, user, project_id)


@router.patch(
    "/{project_id}",
    response_model=ProjectOut,
    summary="Update a project",
    description="Requires the project `owner` role. Only supplied fields are changed.",
)
def update_project(
    project_id: str,
    payload: ProjectUpdate,
    user: CurrentUser,
    session: SessionDep,
) -> ProjectOut:
    return project_service.update_project(session, user, project_id, payload)


@router.delete(
    "/{project_id}",
    status_code=204,
    response_class=Response,
    summary="Archive a project",
    description=(
        "Soft-archives the project and all of its documents in one transaction. The body must "
        "repeat the project name in `confirm`; an already archived project is a no-op."
    ),
    responses={204: {"description": "Project archived"}},
)
def archive_project(
    project_id: str,
    payload: ArchiveRequest,
    user: CurrentUser,
    session: SessionDep,
) -> Response:
    project_service.archive_project(session, user, project_id, payload.confirm)
    return Response(status_code=204)


@router.get(
    "/{project_id}/members",
    response_model=list[MemberOut],
    summary="List project members",
)
def list_members(project_id: str, user: CurrentUser, session: SessionDep) -> list[MemberOut]:
    return project_service.list_members(session, user, project_id)


@router.post(
    "/{project_id}/members",
    status_code=201,
    response_model=MemberOut,
    summary="Add a project member",
    description="Requires the project `owner` role. The invited account must already exist.",
    responses={
        409: {"model": ErrorEnvelope, "description": "User is already a member"},
        422: {"model": ErrorEnvelope, "description": "No account with that email"},
    },
)
def add_member(
    project_id: str,
    payload: MemberAdd,
    user: CurrentUser,
    session: SessionDep,
) -> MemberOut:
    return project_service.add_member(session, user, project_id, payload)


@router.patch(
    "/{project_id}/members/{user_id}",
    response_model=MemberOut,
    summary="Change a member's role",
    description="Demoting or removing the final owner returns `409 LAST_OWNER`.",
)
def update_member(
    project_id: str,
    user_id: str,
    payload: MemberUpdate,
    user: CurrentUser,
    session: SessionDep,
) -> MemberOut:
    return project_service.update_member(session, user, project_id, user_id, payload.role)


@router.delete(
    "/{project_id}/members/{user_id}",
    status_code=204,
    response_class=Response,
    summary="Remove a project member",
    responses={204: {"description": "Membership removed"}},
)
def remove_member(
    project_id: str, user_id: str, user: CurrentUser, session: SessionDep
) -> Response:
    project_service.remove_member(session, user, project_id, user_id)
    return Response(status_code=204)

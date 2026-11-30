"""Request and response schemas for projects and membership."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

ProjectRole = Literal["owner", "editor", "viewer"]

_FIELD_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class ProjectValidation(BaseModel):
    """Per-project metadata requirements (FR-VALID-03, reserved for the extraction phase)."""

    required_fields: list[str] = Field(default_factory=list, max_length=25)

    @field_validator("required_fields")
    @classmethod
    def _validate_field_names(cls, values: list[str]) -> list[str]:
        cleaned: list[str] = []
        for value in values:
            name = value.strip()
            if not _FIELD_NAME_PATTERN.fullmatch(name):
                raise ValueError(
                    f"'{name}' is not a valid field name; use snake_case starting with a letter."
                )
            if name in cleaned:
                raise ValueError(f"Duplicate field '{name}'.")
            cleaned.append(name)
        return cleaned


class ProjectCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "name": "Q4 Vendor Invoices",
                    "description": "Invoices received for Q4 2026",
                    "validation": {"required_fields": ["invoice_number", "issue_date"]},
                }
            ]
        }
    )

    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    validation: ProjectValidation | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("Project name must not be blank.")
        return name

    @field_validator("description")
    @classmethod
    def _strip_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        description = value.strip()
        return description or None


class ProjectUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    validation: ProjectValidation | None = None

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        name = value.strip()
        if not name:
            raise ValueError("Project name must not be blank.")
        return name


class ArchiveRequest(BaseModel):
    confirm: str = Field(min_length=1, description="Repeat the project name to confirm archival.")


class ProjectOut(BaseModel):
    id: str
    name: str
    description: str | None = None
    role: ProjectRole | None = Field(
        default=None,
        description="Caller's project role; null when a platform admin is not a member.",
    )
    member_count: int
    document_count: int
    validation: ProjectValidation | None = None
    is_archived: bool
    created_at: datetime
    updated_at: datetime


class MemberAdd(BaseModel):
    email: EmailStr
    role: ProjectRole

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class MemberUpdate(BaseModel):
    role: ProjectRole


class MemberOut(BaseModel):
    user_id: str
    email: EmailStr
    name: str
    role: ProjectRole
    created_at: datetime

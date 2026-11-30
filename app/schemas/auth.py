"""Request and response schemas for identity endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class RegisterRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "email": "ana@example.com",
                    "password": "correct-horse-9",
                    "name": "Ana Lima",
                }
            ]
        }
    )

    email: EmailStr
    password: str = Field(
        min_length=1,
        max_length=128,
        description="At least 10 characters, including a letter and a digit.",
    )
    name: str = Field(min_length=1, max_length=120)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()

    @field_validator("name")
    @classmethod
    def _strip_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("Name must not be blank.")
        return name


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _normalize_email(cls, value: EmailStr) -> str:
        return str(value).strip().lower()


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=20, max_length=512)


class LogoutRequest(BaseModel):
    """Optional body: the refresh token whose family should be revoked as well."""

    refresh_token: str | None = Field(default=None, max_length=512)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str = Field(
        description="Single-use token; exchange it at /auth/refresh. Stored server-side as a hash."
    )
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(description="Access token lifetime in seconds.", examples=[900])
    refresh_expires_in: int = Field(
        description="Refresh token lifetime in seconds.", examples=[604800]
    )


class UserOut(BaseModel):
    id: str
    email: EmailStr
    name: str
    role: Literal["admin", "member"]
    created_at: datetime

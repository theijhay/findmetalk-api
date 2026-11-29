"""Email OTP, consent and session issuance contract (FR-AUTH-1, FR-AUTH-2, FR-AUTH-4)."""

from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StrictBool, StrictStr, field_validator
from pydantic_core import PydanticCustomError

from api.core.auth_crypto import canonical_email

MINIMUM_AGE = 18


class CodeRequest(BaseModel):
    email: StrictStr

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        try:
            return canonical_email(value)
        except ValueError:
            raise PydanticCustomError("auth.email_invalid", "auth.email_invalid") from None


class VerifyRequest(CodeRequest):
    code: Annotated[StrictStr, Field(min_length=6, max_length=6, pattern=r"^[0-9]{6}$")]
    invite_code: StrictStr | None = None


class CodeResponse(BaseModel):
    expires_in_seconds: int
    resend_after_seconds: int


class RefreshRequest(BaseModel):
    refresh_token: StrictStr


class UserMe(BaseModel):
    id: UUID
    email: str
    status: Literal["active", "suspended", "banned"]
    role: Literal["user", "moderator", "owner"]
    age_confirmed_at: datetime | None = None
    rules_version_accepted: str | None = None
    recording_notice_version_accepted: str | None = None
    needs_acceptance: bool = True
    has_profile: bool = False
    created_at: datetime


class TokenPair(BaseModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105 - protocol discriminator, not a credential
    expires_in_seconds: int


class VerifyResponse(TokenPair):
    is_new_user: bool
    user: UserMe


class ConsentRequirements(BaseModel):
    minimum_age: int = MINIMUM_AGE
    rules_version: str
    recording_notice_version: str

    def is_satisfied_by(
        self,
        *,
        age_confirmed_at: datetime | None,
        rules_version_accepted: str | None,
        recording_notice_version_accepted: str | None,
    ) -> bool:
        return (
            age_confirmed_at is not None
            and rules_version_accepted == self.rules_version
            and recording_notice_version_accepted == self.recording_notice_version
        )


class ConsentRequest(BaseModel):
    age_confirmed: StrictBool
    rules_version: Annotated[StrictStr, Field(min_length=1, max_length=64)]
    recording_notice_version: Annotated[StrictStr, Field(min_length=1, max_length=64)]

    @field_validator("age_confirmed")
    @classmethod
    def require_age_confirmation(cls, value: bool) -> bool:
        if value is not True:
            raise PydanticCustomError("consent.age_required", "consent.age_required")
        return value


class SignupModeResponse(BaseModel):
    signup_mode: Literal["open", "invite_only"]


class InviteSummary(BaseModel):
    id: UUID
    state: Literal["unused", "used"]
    created_at: datetime
    used_at: datetime | None = None


class InviteCreated(InviteSummary):
    code: str
    link: str


class InviteListResponse(BaseModel):
    items: list[InviteSummary]
    next_cursor: str | None = None

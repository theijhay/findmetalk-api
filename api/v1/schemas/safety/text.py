"""Text moderation schemas shared across modules (FR-PROF-1, spec 7.2, spec 7.8)."""

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel


class TextKind(StrEnum):
    DISPLAY_NAME = "display_name"
    STATUS = "status"
    CIRCLE_TITLE = "circle_title"


TextRejectionCode = Literal["text.profanity", "text.impersonation"]


class TextVerdict(BaseModel):
    ok: bool
    code: TextRejectionCode | None = None

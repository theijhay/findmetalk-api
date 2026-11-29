"""Unit tests for invite code helpers, cursor encoding and SIGNUP_MODE setting (FR-AUTH-7)."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.exceptions import RequestValidationError

from api.core.pagination import decode_cursor, encode_cursor
from api.utils.settings import Settings
from api.v1.services.auth.invites import generate_invite_code, normalize_invite_code

_REQUIRED = {"DB_URL": "postgresql://u:p@h/d", "REDIS_URL": "redis://h:6379/0"}


def test_generated_invite_code_format_and_normalization() -> None:
    """FR-AUTH-7: invite codes follow XXXX-XXXX-XXXX and normalize case/hyphens."""
    code = generate_invite_code()
    parts = code.split("-")
    assert len(parts) == 3
    assert all(len(part) == 4 and part.isalnum() and part.isupper() for part in parts)
    assert normalize_invite_code(code.lower()) == "".join(parts)
    assert normalize_invite_code(f"  {parts[0]} {parts[1]}-{parts[2]}  ") == "".join(parts)


def test_cursor_round_trip_and_invalid_cursor_rejection() -> None:
    """API conventions: cursors round-trip cleanly and invalid tokens raise 422."""
    now = datetime.now(UTC)
    item_id = uuid4()
    token = encode_cursor(now, item_id)
    assert decode_cursor(token) == (now, item_id)

    for bad in ("not-base64!", "e30", "W10"):
        with pytest.raises(RequestValidationError):
            decode_cursor(bad)


def test_signup_mode_setting_accepts_only_open_or_invite_only() -> None:
    """FR-AUTH-7: SIGNUP_MODE defaults to open and refuses invalid modes."""
    assert Settings.model_validate(_REQUIRED).SIGNUP_MODE == "open"
    assert Settings.model_validate({**_REQUIRED, "SIGNUP_MODE": "invite_only"}).SIGNUP_MODE == "invite_only"
    with pytest.raises(ValueError):
        Settings.model_validate({**_REQUIRED, "SIGNUP_MODE": "closed"})

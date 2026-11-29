"""Unit tests for consent schemas and satisfaction rules (FR-AUTH-2, SAFE-1, SAFE-8, REC-2)."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from api.v1.schemas.auth.auth import MINIMUM_AGE, ConsentRequest, ConsentRequirements


def test_consent_request_requires_explicit_true_age_confirmation() -> None:
    """FR-AUTH-2, SAFE-1: age_confirmed must be a strict boolean true."""
    valid = ConsentRequest(age_confirmed=True, rules_version="1", recording_notice_version="1")
    assert valid.age_confirmed is True

    for invalid in (False, "true", 1, None):
        with pytest.raises(ValidationError) as exc:
            ConsentRequest.model_validate(
                {
                    "age_confirmed": invalid,
                    "rules_version": "1",
                    "recording_notice_version": "1",
                }
            )
        if invalid is False:
            assert exc.value.errors()[0]["type"] == "consent.age_required"


def test_consent_requirements_satisfaction_requires_age_and_both_current_versions() -> None:
    """FR-AUTH-2, SAFE-8, REC-2: missing age or any outdated version fails satisfaction."""
    requirements = ConsentRequirements(
        minimum_age=MINIMUM_AGE, rules_version="2", recording_notice_version="3"
    )
    now = datetime.now(UTC)

    assert requirements.is_satisfied_by(
        age_confirmed_at=now,
        rules_version_accepted="2",
        recording_notice_version_accepted="3",
    )
    assert not requirements.is_satisfied_by(
        age_confirmed_at=None,
        rules_version_accepted="2",
        recording_notice_version_accepted="3",
    )
    assert not requirements.is_satisfied_by(
        age_confirmed_at=now,
        rules_version_accepted="1",
        recording_notice_version_accepted="3",
    )
    assert not requirements.is_satisfied_by(
        age_confirmed_at=now,
        rules_version_accepted="2",
        recording_notice_version_accepted="2",
    )

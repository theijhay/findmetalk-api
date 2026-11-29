"""Unit tests for circle state machine and host handover selection (FR-GRP-1, FR-GRP-4)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from api.v1.services.circles.state_machine import (
    IllegalCircleTransition,
    can_join_circle_state,
    choose_next_host,
    transition_circle_state,
)


def test_circle_state_transitions_and_joinability() -> None:
    assert transition_circle_state("forming", "active") == ("active", True)
    assert transition_circle_state("active", "locked") == ("locked", True)
    assert transition_circle_state("locked", "active") == ("active", True)
    assert transition_circle_state("active", "ended") == ("ended", True)
    assert transition_circle_state("locked", "ended") == ("ended", True)
    assert transition_circle_state("ended", "ended") == ("ended", False)

    for bad_target in ("forming", "active", "locked"):
        with pytest.raises(IllegalCircleTransition):
            transition_circle_state("ended", bad_target)

    assert can_join_circle_state("forming") is True
    assert can_join_circle_state("active") is True
    assert can_join_circle_state("locked") is False
    assert can_join_circle_state("ended") is False


def test_choose_next_host_picks_longest_present_member() -> None:
    now = datetime.now(UTC)
    first = uuid4()
    second = uuid4()
    third = uuid4()
    assert choose_next_host([]) is None
    assert (
        choose_next_host(
            [
                (third, now + timedelta(seconds=20)),
                (first, now),
                (second, now + timedelta(seconds=10)),
            ]
        )
        == first
    )

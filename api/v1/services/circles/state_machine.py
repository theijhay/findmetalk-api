"""Pure circle state machine and deterministic host handover rules (FR-GRP-1, FR-GRP-4)."""

from datetime import datetime
from uuid import UUID

from api.v1.schemas.circles.circles import CircleState

_ALLOWED_TRANSITIONS: dict[CircleState, frozenset[CircleState]] = {
    "forming": frozenset({"active", "locked", "ended"}),
    "active": frozenset({"locked", "ended"}),
    "locked": frozenset({"active", "ended"}),
    "ended": frozenset(),
}


class IllegalCircleTransition(ValueError):
    """Raised when a circle state transition is not permitted."""


def transition_circle_state(current: CircleState, target: CircleState) -> tuple[CircleState, bool]:
    """Return ``(new_state, changed)`` or raise ``IllegalCircleTransition``."""
    if current == target:
        return current, False
    if target not in _ALLOWED_TRANSITIONS[current]:
        raise IllegalCircleTransition(f"{current} -> {target}")
    return target, True


def can_join_circle_state(state: CircleState) -> bool:
    return state in ("forming", "active")


def choose_next_host(active_members: list[tuple[UUID, datetime]]) -> UUID | None:
    """Pick the longest-present active member as the next host (tie-break by UUID string)."""
    if not active_members:
        return None
    winner = min(active_members, key=lambda item: (item[1], str(item[0])))
    return winner[0]

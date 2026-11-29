"""Unit tests for the call request state machine and visibility rules (FR-CALL-4, TR-2)."""

import pytest

from api.v1.schemas.calls.requests import CallRequestInternalState
from api.v1.services.calls.state_machine import (
    IllegalCallRequestTransition,
    TerminalAction,
    callee_visible_state,
    caller_visible_state,
    transition_call_request,
)

TERMINAL_STATES: tuple[TerminalAction, ...] = (
    "accepted",
    "skipped",
    "expired",
    "cancelled",
    "failed",
)


@pytest.mark.parametrize("target", TERMINAL_STATES)
def test_ringing_transitions_to_every_terminal_state(target: TerminalAction) -> None:
    """TR-2: ringing may transition cleanly to any terminal state."""
    assert transition_call_request("ringing", target) == (target, True)


@pytest.mark.parametrize("state", TERMINAL_STATES)
def test_repeating_same_terminal_transition_is_idempotent(state: TerminalAction) -> None:
    """TR-2: repeating an already-applied terminal action is idempotent."""
    assert transition_call_request(state, state) == (state, False)


@pytest.mark.parametrize("current", TERMINAL_STATES)
@pytest.mark.parametrize("target", TERMINAL_STATES)
def test_conflicting_terminal_transitions_are_refused(
    current: TerminalAction, target: TerminalAction
) -> None:
    """TR-2: conflicting transitions from a closed request raise IllegalCallRequestTransition."""
    if current == target:
        return
    with pytest.raises(IllegalCallRequestTransition):
        transition_call_request(current, target)


def test_caller_cannot_distinguish_skip_expiry_or_failure() -> None:
    """FR-CALL-4: skipped, expired and failed all project to identical unavailable state for caller."""
    for hidden in ("skipped", "expired", "failed"):
        state: CallRequestInternalState = hidden
        assert caller_visible_state(state) == "unavailable"
    assert caller_visible_state("ringing") == "ringing"
    assert caller_visible_state("accepted") == "accepted"
    assert caller_visible_state("cancelled") == "cancelled"
    assert callee_visible_state("skipped") == "skipped"
    assert callee_visible_state("expired") == "expired"
    assert callee_visible_state("cancelled") == "cancelled"

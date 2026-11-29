"""Pure server-side call request state machine and visibility projections (FR-CALL-4, TR-2)."""

from typing import Literal

from api.v1.schemas.calls.requests import CallRequestInternalState, CallRequestPublicState

TerminalAction = Literal["accepted", "skipped", "expired", "cancelled", "failed"]


class IllegalCallRequestTransition(Exception):
    """Raised when a call request cannot transition to the requested target state."""

    def __init__(self, current: CallRequestInternalState, target: TerminalAction) -> None:
        self.current = current
        self.target = target
        super().__init__(f"{current} -> {target}")


def transition_call_request(
    current: CallRequestInternalState, target: TerminalAction
) -> tuple[CallRequestInternalState, bool]:
    """Validate and compute a state transition.

    Returns ``(new_state, changed)``. Repeating an already-completed terminal
    transition is idempotent and returns ``(current, False)``. Conflicting
    terminal transitions raise ``IllegalCallRequestTransition``.
    """
    if current == "ringing":
        return target, True
    if current == target:
        return current, False
    raise IllegalCallRequestTransition(current, target)


def caller_visible_state(state: CallRequestInternalState) -> CallRequestPublicState:
    """Project internal state for the caller: skip, expiry and failure are identical."""
    if state in ("skipped", "expired", "failed"):
        return "unavailable"
    if state == "ringing":
        return "ringing"
    if state == "accepted":
        return "accepted"
    return "cancelled"


def callee_visible_state(state: CallRequestInternalState) -> CallRequestPublicState:
    if state == "failed":
        return "expired"
    return state

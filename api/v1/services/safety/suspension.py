"""Suspension side-effect coordination across presence, realtime and calls (SAFE-1, SAFE-4)."""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from api.v1.services.presence.presence import close_presence
from api.v1.services.presence.realtime import publish_user_control
from api.v1.services.presence.ws import WS_CLOSE_REVOKED_OR_SUSPENDED

UserSuspendedListener = Callable[[UUID, UUID | None], Awaitable[None]]
_user_suspended_listeners: list[UserSuspendedListener] = []


def register_user_suspended_listener(listener: UserSuspendedListener) -> None:
    if listener not in _user_suspended_listeners:
        _user_suspended_listeners.append(listener)


async def notify_user_suspended(
    user_id: UUID,
    *,
    moderation_action_id: UUID | None = None,
    final_event: tuple[str, dict[str, Any]] | None = None,
) -> None:
    for listener in list(_user_suspended_listeners):
        await listener(user_id, moderation_action_id)

    await close_presence(user_id)
    await publish_user_control(
        user_id,
        close_code=WS_CLOSE_REVOKED_OR_SUSPENDED,
        final_event=final_event,
    )

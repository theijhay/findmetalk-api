"""Open-to-talk presence lifecycle, heartbeats and device takeover (FR-CLOUD-1, FR-CLOUD-2, FR-AUTH-5)."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import HTTPException

from api.core.errors import raise_validation_error
from api.utils.settings import settings
from api.v1.schemas.admin.config import ConfigKey
from api.v1.schemas.presence.presence import (
    STATUS_PRESET_SET,
    PresenceOpenRequest,
    PresenceState,
    PresenceStatusInput,
)
from api.v1.schemas.profiles.profile import PresenceStatusSummary
from api.v1.schemas.safety.text import TextKind
from api.v1.services.admin.config import get_config
from api.v1.services.presence.realtime import publish_user_control
from api.v1.services.presence.store import (
    read_presence_record,
    refresh_presence_ttl,
    remove_presence_record,
    write_presence_record,
)
from api.v1.services.presence.ws import WS_CLOSE_REPLACED, WsConnection, register_client_handler
from api.v1.services.profiles.profile import get_profile_me
from api.v1.services.safety.text_moderation import check_text

PresenceEventListener = Callable[[str, UUID, dict[str, Any]], Awaitable[None]]
_event_listeners: list[PresenceEventListener] = []


def register_presence_listener(listener: PresenceEventListener) -> None:
    if listener not in _event_listeners:
        _event_listeners.append(listener)


async def _emit_domain_event(event_name: str, user_id: UUID, payload: dict[str, Any]) -> None:
    for listener in list(_event_listeners):
        await listener(event_name, user_id, payload)


async def _heartbeat_ttl_seconds() -> int:
    value = await get_config(ConfigKey.HEARTBEAT_TTL_SECONDS)
    return int(value) if isinstance(value, int) else 30


async def _validate_status(
    status: PresenceStatusInput | None, *, field_prefix: str = "status"
) -> PresenceStatusSummary | None:
    if status is None:
        return None
    preset = status.preset
    custom = status.custom.strip() if status.custom is not None else None
    if custom == "":
        custom = None

    if preset is None and custom is None:
        return None
    if preset is not None and custom is not None:
        raise_validation_error([(field_prefix, "presence.status_exclusive")])
    if preset is not None:
        if preset not in STATUS_PRESET_SET:
            raise_validation_error([(f"{field_prefix}.preset", "presence.unknown_preset")])
        return PresenceStatusSummary(preset=preset, custom=None)

    assert custom is not None
    custom_field = f"{field_prefix}.custom" if field_prefix else "custom"
    if len(custom) > 60:
        raise_validation_error([(custom_field, "presence.status_length")])
    verdict = await check_text(custom, TextKind.STATUS)
    if not verdict.ok and verdict.code is not None:
        raise_validation_error([(custom_field, verdict.code)])
    return PresenceStatusSummary(preset=None, custom=custom)


async def get_presence(user_id: UUID) -> PresenceState:
    ttl_seconds = await _heartbeat_ttl_seconds()
    record = await read_presence_record(user_id)
    if record is None:
        return PresenceState(
            state="closed",
            status=None,
            opened_at=None,
            heartbeat_interval_seconds=settings.WS_HEARTBEAT_INTERVAL_SECONDS,
            ttl_seconds=ttl_seconds,
        )
    return PresenceState(
        state=record.state,
        status=record.status,
        opened_at=record.opened_at,
        heartbeat_interval_seconds=settings.WS_HEARTBEAT_INTERVAL_SECONDS,
        ttl_seconds=ttl_seconds,
    )


async def open_presence(user_id: UUID, session_id: UUID, body: PresenceOpenRequest) -> PresenceState:
    profile = await get_profile_me(user_id)
    validated_status = await _validate_status(body.status, field_prefix="status")
    ttl_seconds = await _heartbeat_ttl_seconds()

    existing = await read_presence_record(user_id)
    device_id = str(session_id)
    took_over = False
    if existing is not None and existing.device and existing.device != device_id:
        if not body.take_over:
            raise HTTPException(409, detail="presence.open_elsewhere")
        took_over = True

    now = datetime.now(UTC)
    opened_at = existing.opened_at if existing is not None and not took_over else now
    state = existing.state if existing is not None and existing.state in ("in_call", "in_circle") else "open"

    await write_presence_record(
        user_id,
        state=state,
        status=validated_status,
        opened_at=opened_at,
        device=device_id,
        languages=list(profile.languages),
        ttl_seconds=ttl_seconds,
    )

    if took_over:
        await publish_user_control(
            user_id,
            close_code=WS_CLOSE_REPLACED,
            except_session_id=session_id,
            final_event=("presence.taken_over", {}),
        )

    if existing is None or took_over:
        await _emit_domain_event(
            "presence.opened",
            user_id,
            {"languages": list(profile.languages), "status": validated_status},
        )
    else:
        await _emit_domain_event(
            "presence.status_changed",
            user_id,
            {"languages": list(profile.languages), "status": validated_status},
        )

    return PresenceState(
        state=state,
        status=validated_status,
        opened_at=opened_at,
        heartbeat_interval_seconds=settings.WS_HEARTBEAT_INTERVAL_SECONDS,
        ttl_seconds=ttl_seconds,
    )


async def update_presence_status(user_id: UUID, session_id: UUID, body: PresenceStatusInput) -> PresenceState:
    existing = await read_presence_record(user_id)
    if existing is None or existing.device != str(session_id):
        raise HTTPException(409, detail="presence.not_open")
    validated_status = await _validate_status(body, field_prefix="")
    ttl_seconds = await _heartbeat_ttl_seconds()
    next_state = existing.state if existing.state in ("in_call", "in_circle") else "open"

    await write_presence_record(
        user_id,
        state=next_state,
        status=validated_status,
        opened_at=existing.opened_at,
        device=existing.device,
        languages=list(existing.languages),
        ttl_seconds=ttl_seconds,
    )
    await _emit_domain_event(
        "presence.status_changed",
        user_id,
        {"languages": list(existing.languages), "status": validated_status},
    )
    return PresenceState(
        state=next_state,
        status=validated_status,
        opened_at=existing.opened_at,
        heartbeat_interval_seconds=settings.WS_HEARTBEAT_INTERVAL_SECONDS,
        ttl_seconds=ttl_seconds,
    )


async def close_presence(user_id: UUID) -> None:
    existing = await read_presence_record(user_id)
    languages = existing.languages if existing is not None else ()
    await remove_presence_record(user_id, languages=languages)
    if existing is not None:
        await _emit_domain_event("presence.closed", user_id, {"languages": list(languages)})


async def _handle_presence_heartbeat(conn: WsConnection, _data: dict[str, Any], _ref: str | None) -> None:
    ttl_seconds = await _heartbeat_ttl_seconds()
    await refresh_presence_ttl(conn.user_id, session_id=conn.session_id, ttl_seconds=ttl_seconds)


register_client_handler("presence.heartbeat", _handle_presence_heartbeat)

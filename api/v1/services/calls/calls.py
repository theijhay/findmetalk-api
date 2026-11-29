"""Voice call lifecycle, LiveKit room coordination and reconnect windows (FR-CALL-6..FR-CALL-9, Spec 7.5)."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import and_, or_, select

from api.db.database import AsyncSessionLocal
from api.utils.settings import settings
from api.v1.models.calls.call import Call
from api.v1.schemas.admin.config import ConfigKey, RecordingSwitches, recording_enabled
from api.v1.schemas.calls.calls import (
    CallAcceptResponse,
    CallEndedEventData,
    CallEndReason,
    CallParticipant,
    CallParticipantEventData,
    CallResponse,
    CallStartedEventData,
)
from api.v1.schemas.safety.blocks import BlockSource
from api.v1.services.admin.config import get_config
from api.v1.services.calls.requests import (
    accept_call_request,
    withdraw_pending_requests_between,
    withdraw_pending_requests_for_user,
)
from api.v1.services.media_tokens.livekit import (
    get_media_provider,
    register_call_room_resolver,
    register_livekit_webhook_handler,
)
from api.v1.services.presence.realtime import publish_user_event
from api.v1.services.presence.store import set_presence_activity
from api.v1.services.profiles.profile import get_profile_cards_by_ids
from api.v1.services.safety.blocks import register_block_created_listener
from api.v1.services.safety.suspension import register_user_suspended_listener

logger = logging.getLogger(__name__)
CallEndedListener = Callable[[Call], Awaitable[None]]
_call_ended_listeners: list[CallEndedListener] = []
_reconnect_tasks: dict[tuple[UUID, UUID], asyncio.Task[None]] = {}


def register_call_ended_listener(listener: CallEndedListener) -> None:
    if listener not in _call_ended_listeners:
        _call_ended_listeners.append(listener)


def _cancel_reconnect_task(key: tuple[UUID, UUID]) -> None:
    task = _reconnect_tasks.pop(key, None)
    if task is not None and task is not asyncio.current_task() and not task.done():
        task.cancel()


def _cancel_call_reconnect_tasks(call_id: UUID) -> None:
    for key in [k for k in _reconnect_tasks if k[0] == call_id]:
        _cancel_reconnect_task(key)


async def cancel_all_reconnect_tasks() -> None:
    tasks = list(_reconnect_tasks.values())
    _reconnect_tasks.clear()
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _heartbeat_ttl() -> int:
    value = await get_config(ConfigKey.HEARTBEAT_TTL_SECONDS)
    return int(value) if isinstance(value, int) else 30


async def reconnect_window_seconds() -> int:
    value = await get_config(ConfigKey.RECONNECT_WINDOW_SECONDS)
    return int(value) if isinstance(value, int) else 15


async def _is_call_recorded(countries: list[str | None]) -> bool:
    raw = await get_config(ConfigKey.RECORDINGS_ENABLED)
    switches = RecordingSwitches.model_validate(raw)
    if not countries:
        return recording_enabled(switches, country=None, kind="call")
    return all(recording_enabled(switches, country=country, kind="call") for country in countries)


async def _build_call_response(call: Call) -> CallResponse:
    cards = await get_profile_cards_by_ids([call.caller_id, call.callee_id])
    participants: list[CallParticipant] = []
    for uid in (call.caller_id, call.callee_id):
        card = cards.get(uid)
        participants.append(
            CallParticipant(
                user_id=uid,
                display_name=card.display_name if card is not None else "Unknown",
                avatar_id=card.avatar_id if card is not None else "avatar_01",
            )
        )
    return CallResponse(
        id=call.id,
        request_id=call.request_id,
        participants=participants,
        started_at=call.started_at,
        ended_at=call.ended_at,
        recorded=call.recorded,
    )


async def accept_and_start_call(request_id: UUID, *, callee_id: UUID) -> CallAcceptResponse:
    req = await accept_call_request(request_id, callee_id=callee_id)
    media = get_media_provider()
    created_new = False

    async with AsyncSessionLocal.begin() as db:
        existing = await db.scalar(select(Call).where(Call.request_id == req.id).with_for_update())
        if existing is None:
            cards = await get_profile_cards_by_ids([req.caller_id, req.callee_id])
            recorded = await _is_call_recorded(
                [cards[uid].country if uid in cards else None for uid in (req.caller_id, req.callee_id)]
            )
            call_id = uuid4()
            room_name = f"call_{call_id}"
            now = datetime.now(UTC)
            existing = Call(
                id=call_id,
                request_id=req.id,
                caller_id=req.caller_id,
                callee_id=req.callee_id,
                room_name=room_name,
                started_at=now,
                recorded=recorded,
            )
            db.add(existing)
            await db.flush()
            created_new = True

    if created_new:
        await media.create_room(existing.room_name, max_participants=2)
        ttl = await _heartbeat_ttl()
        await set_presence_activity(req.caller_id, state="in_call", ttl_seconds=ttl)
        await set_presence_activity(req.callee_id, state="in_call", ttl_seconds=ttl)

    call_schema = await _build_call_response(existing)
    callee_token = await media.issue_token(
        existing.room_name, callee_id, ttl_seconds=settings.MEDIA_TOKEN_TTL_SECONDS
    )

    if created_new:
        caller_token = await media.issue_token(
            existing.room_name, req.caller_id, ttl_seconds=settings.MEDIA_TOKEN_TTL_SECONDS
        )
        await publish_user_event(
            req.caller_id,
            "call.started",
            CallStartedEventData(call=call_schema, media=caller_token),
        )

    return CallAcceptResponse(request=req, call=call_schema, media=callee_token)


async def get_call(call_id: UUID, *, viewer_id: UUID) -> CallResponse:
    async with AsyncSessionLocal() as db:
        call = await db.get(Call, call_id)
    if call is None or viewer_id not in (call.caller_id, call.callee_id):
        raise HTTPException(404, detail="not_found")
    return await _build_call_response(call)


async def end_call_with_reason(call_id: UUID, *, reason: CallEndReason) -> CallResponse | None:
    now = datetime.now(UTC)
    ended_now = False
    async with AsyncSessionLocal.begin() as db:
        call = await db.get(Call, call_id, with_for_update=True)
        if call is None:
            return None
        if call.ended_at is None:
            call.ended_at = now
            call.end_reason = reason
            ended_now = True

    if ended_now:
        _cancel_call_reconnect_tasks(call.id)
        try:
            await get_media_provider().end_room(call.room_name)
        except Exception as exc:
            logger.warning("Failed to close media room for call %s: %s", call.id, type(exc).__name__)
        ttl = await _heartbeat_ttl()
        await set_presence_activity(call.caller_id, state="open", ttl_seconds=ttl)
        await set_presence_activity(call.callee_id, state="open", ttl_seconds=ttl)
        ended_event = CallEndedEventData(call_id=call.id)
        await publish_user_event(call.caller_id, "call.ended", ended_event)
        await publish_user_event(call.callee_id, "call.ended", ended_event)
        for listener in list(_call_ended_listeners):
            await listener(call)

    return await _build_call_response(call)


async def end_call_by_participant(call_id: UUID, *, participant_id: UUID) -> CallResponse:
    async with AsyncSessionLocal() as db:
        call = await db.get(Call, call_id)
    if call is None or participant_id not in (call.caller_id, call.callee_id):
        raise HTTPException(404, detail="not_found")
    reason: CallEndReason = "hangup_caller" if participant_id == call.caller_id else "hangup_callee"
    result = await end_call_with_reason(call_id, reason=reason)
    if result is None:
        raise HTTPException(404, detail="not_found")
    return result


async def end_active_calls_between(user_a: UUID, user_b: UUID, *, reason: CallEndReason) -> list[UUID]:
    async with AsyncSessionLocal() as db:
        call_ids = list(
            (
                await db.scalars(
                    select(Call.id).where(
                        Call.ended_at.is_(None),
                        or_(
                            and_(Call.caller_id == user_a, Call.callee_id == user_b),
                            and_(Call.caller_id == user_b, Call.callee_id == user_a),
                        ),
                    )
                )
            ).all()
        )
    for call_id in call_ids:
        await end_call_with_reason(call_id, reason=reason)
    return call_ids


async def is_user_in_active_call(user_id: UUID) -> bool:
    async with AsyncSessionLocal() as db:
        found = await db.scalar(
            select(Call.id)
            .where(Call.ended_at.is_(None), or_(Call.caller_id == user_id, Call.callee_id == user_id))
            .limit(1)
        )
    return found is not None


async def end_all_active_calls_for_user(user_id: UUID, *, reason: CallEndReason) -> list[UUID]:
    async with AsyncSessionLocal() as db:
        call_ids = list(
            (
                await db.scalars(
                    select(Call.id).where(
                        Call.ended_at.is_(None),
                        or_(Call.caller_id == user_id, Call.callee_id == user_id),
                    )
                )
            ).all()
        )
    for call_id in call_ids:
        await end_call_with_reason(call_id, reason=reason)
    return call_ids


async def _resolve_call_room(call_id: UUID, user_id: UUID) -> str:
    async with AsyncSessionLocal() as db:
        call = await db.get(Call, call_id)
    if call is None or user_id not in (call.caller_id, call.callee_id):
        raise HTTPException(404, detail="not_found")
    if call.ended_at is not None:
        raise HTTPException(409, detail="call.ended")
    return call.room_name


async def _handle_livekit_webhook(payload: dict[str, Any]) -> None:
    event = payload.get("event")
    room = payload.get("room")
    participant = payload.get("participant")
    if not isinstance(event, str) or not isinstance(room, dict):
        return
    room_name = room.get("name")
    if not isinstance(room_name, str) or not room_name.startswith("call_"):
        return
    try:
        call_id = UUID(room_name[len("call_") :])
    except ValueError:
        return

    if event == "room_finished":
        await end_call_with_reason(call_id, reason="network")
        return

    if not isinstance(participant, dict) or not isinstance(participant.get("identity"), str):
        return
    try:
        user_id = UUID(participant["identity"])
    except ValueError:
        return

    async with AsyncSessionLocal() as db:
        call = await db.get(Call, call_id)
    if call is None or call.ended_at is not None or user_id not in (call.caller_id, call.callee_id):
        return
    other_id = call.callee_id if user_id == call.caller_id else call.caller_id
    key = (call_id, user_id)

    if event == "participant_left":
        await publish_user_event(
            other_id,
            "call.participant_reconnecting",
            CallParticipantEventData(call_id=call_id, user_id=user_id),
        )
        window = await reconnect_window_seconds()

        async def _expire_reconnect() -> None:
            try:
                await asyncio.sleep(window)
                await end_call_with_reason(call_id, reason="network")
            except asyncio.CancelledError:
                pass
            finally:
                _reconnect_tasks.pop(key, None)

        _cancel_reconnect_task(key)
        _reconnect_tasks[key] = asyncio.create_task(_expire_reconnect())
    elif event == "participant_joined":
        if key in _reconnect_tasks:
            _cancel_reconnect_task(key)
            await publish_user_event(
                other_id,
                "call.participant_reconnected",
                CallParticipantEventData(call_id=call_id, user_id=user_id),
            )


async def _on_block_created(blocker_id: UUID, blocked_id: UUID, source: BlockSource) -> None:
    await withdraw_pending_requests_between(blocker_id, blocked_id)
    reason: CallEndReason = "reported" if source == "report" else "blocked"
    await end_active_calls_between(blocker_id, blocked_id, reason=reason)


async def _on_user_suspended(user_id: UUID, _moderation_action_id: UUID | None) -> None:
    await withdraw_pending_requests_for_user(user_id)
    await end_all_active_calls_for_user(user_id, reason="admin")


register_call_room_resolver(_resolve_call_room)
register_livekit_webhook_handler(_handle_livekit_webhook)
register_block_created_listener(_on_block_created)
register_user_suspended_listener(_on_user_suspended)

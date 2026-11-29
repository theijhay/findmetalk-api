"""Call request lifecycle, atomic Redis locks and ring-timeout expiry (FR-CALL-1..FR-CALL-4, TR-2, TR-3)."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import and_, or_, select

from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal
from api.v1.models.calls.call_request import CallRequest
from api.v1.schemas.admin.config import ConfigKey
from api.v1.schemas.calls.requests import (
    CallIncomingEventData,
    CallRequestInternalState,
    CallRequestRefEventData,
    CallRequestResponse,
    CallRequestSource,
)
from api.v1.services.admin.config import get_config
from api.v1.services.calls.guardrails import (
    check_and_record_call_request_guardrails,
    record_skip_cooldown,
)
from api.v1.services.calls.state_machine import (
    IllegalCallRequestTransition,
    callee_visible_state,
    caller_visible_state,
    transition_call_request,
)
from api.v1.services.presence.realtime import publish_user_event
from api.v1.services.presence.store import read_presence_record
from api.v1.services.profiles.profile import get_profile_card
from api.v1.services.safety.blocks import is_blocked_either_way

_RELEASE_LOCK_LUA = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

_expiry_tasks: dict[UUID, asyncio.Task[None]] = {}


def cancel_expiry_task(request_id: UUID) -> None:
    task = _expiry_tasks.pop(request_id, None)
    if task is not None and task is not asyncio.current_task() and not task.done():
        task.cancel()


async def cancel_all_expiry_tasks() -> None:
    tasks = list(_expiry_tasks.values())
    _expiry_tasks.clear()
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


def callee_lock_key(callee_id: UUID) -> str:
    return f"lock:callee:{callee_id}"


def caller_lock_key(caller_id: UUID) -> str:
    return f"lock:caller:{caller_id}"


async def ring_timeout_seconds() -> int:
    value = await get_config(ConfigKey.RING_TIMEOUT_SECONDS)
    return int(value) if isinstance(value, int) else 20


async def _release_lock(key: str, token: str) -> None:
    await redis_client.eval(_RELEASE_LOCK_LUA, 1, key, token)


async def release_request_locks(request: CallRequest) -> None:
    cancel_expiry_task(request.id)
    token = str(request.id)
    await _release_lock(callee_lock_key(request.callee_id), token)
    await _release_lock(caller_lock_key(request.caller_id), token)


def _to_response(row: CallRequest, *, viewer_id: UUID) -> CallRequestResponse:
    internal = cast(CallRequestInternalState, row.state)
    visible = caller_visible_state(internal) if viewer_id == row.caller_id else callee_visible_state(internal)
    return CallRequestResponse(
        id=row.id,
        state=visible,
        source=cast(CallRequestSource, row.source),
        caller_id=row.caller_id,
        callee_id=row.callee_id,
        created_at=row.created_at,
        expires_at=row.expires_at,
    )


async def _check_guardrails(caller_id: UUID, callee_id: UUID) -> bool:
    return await check_and_record_call_request_guardrails(caller_id, callee_id)


async def _record_skip_cooldown(caller_id: UUID, callee_id: UUID) -> None:
    await record_skip_cooldown(caller_id, callee_id)


def _schedule_expiry(request_id: UUID, delay_seconds: float) -> None:
    async def _timer() -> None:
        try:
            await asyncio.sleep(max(0.0, delay_seconds))
            await expire_call_request(request_id)
        except asyncio.CancelledError:
            pass
        finally:
            _expiry_tasks.pop(request_id, None)

    cancel_expiry_task(request_id)
    _expiry_tasks[request_id] = asyncio.create_task(_timer())


async def create_call_request(
    caller_id: UUID,
    callee_id: UUID,
    *,
    source: CallRequestSource = "browse",
) -> CallRequestResponse:
    caller_presence = await read_presence_record(caller_id)
    if caller_presence is None or caller_presence.state == "closed":
        raise HTTPException(403, detail="call.caller_not_open")
    if caller_presence.state != "open":
        raise HTTPException(409, detail="call.already_active")

    timeout_sec = await ring_timeout_seconds()
    timeout_ms = timeout_sec * 1000
    request_id = uuid4()
    token = str(request_id)

    caller_locked = await redis_client.set(caller_lock_key(caller_id), token, nx=True, px=timeout_ms)
    if not caller_locked:
        raise HTTPException(409, detail="call.already_active")

    callee_locked = False
    try:
        if caller_id == callee_id or await is_blocked_either_way(caller_id, callee_id):
            raise HTTPException(409, detail="call.unavailable")
        callee_presence = await read_presence_record(callee_id)
        if callee_presence is None or callee_presence.state != "open":
            raise HTTPException(409, detail="call.unavailable")
        if not await _check_guardrails(caller_id, callee_id):
            raise HTTPException(409, detail="call.unavailable")

        callee_locked = bool(
            await redis_client.set(callee_lock_key(callee_id), token, nx=True, px=timeout_ms)
        )
        if not callee_locked:
            raise HTTPException(409, detail="call.unavailable")

        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=timeout_sec)
        async with AsyncSessionLocal.begin() as db:
            row = CallRequest(
                id=request_id,
                caller_id=caller_id,
                callee_id=callee_id,
                state="ringing",
                source=source,
                created_at=now,
                expires_at=expires_at,
            )
            db.add(row)
            await db.flush()
    except Exception:
        if callee_locked:
            await _release_lock(callee_lock_key(callee_id), token)
        await _release_lock(caller_lock_key(caller_id), token)
        raise

    caller_card = await get_profile_card(caller_id, viewer_id=callee_id)
    await publish_user_event(
        callee_id,
        "call.incoming",
        CallIncomingEventData(request_id=row.id, caller=caller_card, expires_at=row.expires_at),
    )
    _schedule_expiry(row.id, float(timeout_sec))
    return _to_response(row, viewer_id=caller_id)


async def expire_call_request(request_id: UUID) -> bool:
    """Transition an overdue ringing request to expired and notify both parties."""
    now = datetime.now(UTC)
    expired_row: CallRequest | None = None
    async with AsyncSessionLocal.begin() as db:
        row = await db.get(CallRequest, request_id, with_for_update=True)
        if row is None or row.state != "ringing" or now < row.expires_at:
            return False
        row.state = "expired"
        row.resolved_at = now
        expired_row = row

    await release_request_locks(expired_row)
    ref = CallRequestRefEventData(request_id=expired_row.id)
    await publish_user_event(expired_row.callee_id, "call.request_withdrawn", ref)
    await publish_user_event(expired_row.caller_id, "call.request_unavailable", ref)
    return True


async def _materialize_expiry_if_needed(row: CallRequest, now: datetime) -> bool:
    if row.state == "ringing" and now >= row.expires_at:
        row.state = "expired"
        row.resolved_at = now
        return True
    return False


async def get_call_request(request_id: UUID, *, viewer_id: UUID) -> CallRequestResponse:
    now = datetime.now(UTC)
    expired_now = False
    async with AsyncSessionLocal.begin() as db:
        row = await db.get(CallRequest, request_id, with_for_update=True)
        if row is None or viewer_id not in (row.caller_id, row.callee_id):
            raise HTTPException(404, detail="not_found")
        expired_now = await _materialize_expiry_if_needed(row, now)

    if expired_now:
        await release_request_locks(row)
        ref = CallRequestRefEventData(request_id=row.id)
        await publish_user_event(row.callee_id, "call.request_withdrawn", ref)
        await publish_user_event(row.caller_id, "call.request_unavailable", ref)

    return _to_response(row, viewer_id=viewer_id)


async def accept_call_request(request_id: UUID, *, callee_id: UUID) -> CallRequestResponse:
    now = datetime.now(UTC)
    changed = False
    expired_now = False
    async with AsyncSessionLocal.begin() as db:
        row = await db.get(CallRequest, request_id, with_for_update=True)
        if row is None or row.callee_id != callee_id:
            raise HTTPException(404, detail="not_found")
        expired_now = await _materialize_expiry_if_needed(row, now)
        if not expired_now:
            try:
                new_state, changed = transition_call_request(
                    cast(CallRequestInternalState, row.state), "accepted"
                )
            except IllegalCallRequestTransition:
                raise HTTPException(409, detail="call.request_closed") from None
            if changed:
                row.state = new_state
                row.resolved_at = now

    if expired_now:
        await release_request_locks(row)
        ref = CallRequestRefEventData(request_id=row.id)
        await publish_user_event(row.callee_id, "call.request_withdrawn", ref)
        await publish_user_event(row.caller_id, "call.request_unavailable", ref)
        raise HTTPException(409, detail="call.request_closed")

    if changed:
        await release_request_locks(row)
        await publish_user_event(
            row.caller_id, "call.request_accepted", CallRequestRefEventData(request_id=row.id)
        )
    return _to_response(row, viewer_id=callee_id)


async def skip_call_request(request_id: UUID, *, callee_id: UUID) -> None:
    now = datetime.now(UTC)
    changed = False
    expired_now = False
    async with AsyncSessionLocal.begin() as db:
        row = await db.get(CallRequest, request_id, with_for_update=True)
        if row is None or row.callee_id != callee_id:
            raise HTTPException(404, detail="not_found")
        expired_now = await _materialize_expiry_if_needed(row, now)
        if not expired_now:
            try:
                new_state, changed = transition_call_request(
                    cast(CallRequestInternalState, row.state), "skipped"
                )
            except IllegalCallRequestTransition:
                raise HTTPException(409, detail="call.request_closed") from None
            if changed:
                row.state = new_state
                row.resolved_at = now

    if expired_now:
        await release_request_locks(row)
        ref = CallRequestRefEventData(request_id=row.id)
        await publish_user_event(row.callee_id, "call.request_withdrawn", ref)
        await publish_user_event(row.caller_id, "call.request_unavailable", ref)
        raise HTTPException(409, detail="call.request_closed")

    if changed:
        await release_request_locks(row)
        await _record_skip_cooldown(row.caller_id, row.callee_id)
        await publish_user_event(
            row.caller_id, "call.request_unavailable", CallRequestRefEventData(request_id=row.id)
        )


async def cancel_call_request(request_id: UUID, *, caller_id: UUID) -> None:
    now = datetime.now(UTC)
    changed = False
    expired_now = False
    async with AsyncSessionLocal.begin() as db:
        row = await db.get(CallRequest, request_id, with_for_update=True)
        if row is None or row.caller_id != caller_id:
            raise HTTPException(404, detail="not_found")
        expired_now = await _materialize_expiry_if_needed(row, now)
        if not expired_now:
            try:
                new_state, changed = transition_call_request(
                    cast(CallRequestInternalState, row.state), "cancelled"
                )
            except IllegalCallRequestTransition:
                raise HTTPException(409, detail="call.request_closed") from None
            if changed:
                row.state = new_state
                row.resolved_at = now

    if expired_now:
        await release_request_locks(row)
        ref = CallRequestRefEventData(request_id=row.id)
        await publish_user_event(row.callee_id, "call.request_withdrawn", ref)
        await publish_user_event(row.caller_id, "call.request_unavailable", ref)
        raise HTTPException(409, detail="call.request_closed")

    if changed:
        await release_request_locks(row)
        await publish_user_event(
            row.callee_id, "call.request_withdrawn", CallRequestRefEventData(request_id=row.id)
        )


async def withdraw_pending_requests_between(user_a: UUID, user_b: UUID) -> list[UUID]:
    now = datetime.now(UTC)
    withdrawn: list[CallRequest] = []
    async with AsyncSessionLocal.begin() as db:
        rows = list(
            (
                await db.scalars(
                    select(CallRequest)
                    .where(
                        CallRequest.state == "ringing",
                        or_(
                            and_(CallRequest.caller_id == user_a, CallRequest.callee_id == user_b),
                            and_(CallRequest.caller_id == user_b, CallRequest.callee_id == user_a),
                        ),
                    )
                    .with_for_update()
                )
            ).all()
        )
        for row in rows:
            row.state = "expired"
            row.resolved_at = now
            withdrawn.append(row)

    for row in withdrawn:
        await release_request_locks(row)
        ref = CallRequestRefEventData(request_id=row.id)
        await publish_user_event(row.callee_id, "call.request_withdrawn", ref)
        await publish_user_event(row.caller_id, "call.request_unavailable", ref)
    return [row.id for row in withdrawn]


async def withdraw_pending_requests_for_user(user_id: UUID) -> list[UUID]:
    now = datetime.now(UTC)
    withdrawn: list[CallRequest] = []
    async with AsyncSessionLocal.begin() as db:
        rows = list(
            (
                await db.scalars(
                    select(CallRequest)
                    .where(
                        CallRequest.state == "ringing",
                        or_(CallRequest.caller_id == user_id, CallRequest.callee_id == user_id),
                    )
                    .with_for_update()
                )
            ).all()
        )
        for row in rows:
            row.state = "expired"
            row.resolved_at = now
            withdrawn.append(row)

    for row in withdrawn:
        await release_request_locks(row)
        ref = CallRequestRefEventData(request_id=row.id)
        await publish_user_event(row.callee_id, "call.request_withdrawn", ref)
        await publish_user_event(row.caller_id, "call.request_unavailable", ref)
    return [row.id for row in withdrawn]

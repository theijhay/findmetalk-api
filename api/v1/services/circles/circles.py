"""Circle creation, joining, host handover, leaving and media tokens (FR-GRP-1, FR-GRP-4, Spec 7.8)."""

import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import asc, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.errors import raise_validation_error
from api.core.media import MediaToken
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal
from api.utils.settings import settings
from api.v1.models.circles.circle import Circle, CircleMember
from api.v1.schemas.admin.config import ConfigKey, RecordingSwitches, recording_enabled
from api.v1.schemas.circles.circles import (
    CircleCreateRequest,
    CircleEndedEventData,
    CircleHostChangedEventData,
    CircleJoinResponse,
    CircleMemberJoinedEventData,
    CircleMemberLeftEventData,
    CircleMemberResponse,
    CircleMemberRole,
    CircleResponse,
    CircleState,
    CircleType,
)
from api.v1.schemas.safety.text import TextKind
from api.v1.services.admin.config import get_config
from api.v1.services.calls.calls import is_user_in_active_call
from api.v1.services.calls.requests import callee_lock_key, caller_lock_key
from api.v1.services.circles.state_machine import (
    can_join_circle_state,
    choose_next_host,
    transition_circle_state,
)
from api.v1.services.media_tokens.livekit import get_media_provider
from api.v1.services.presence.realtime import publish_user_event
from api.v1.services.presence.store import set_presence_activity
from api.v1.services.profiles.options import LANGUAGE_CODE_SET
from api.v1.services.profiles.profile import get_profile_cards_by_ids
from api.v1.services.safety.blocks import get_blocked_user_ids
from api.v1.services.safety.suspension import register_user_suspended_listener
from api.v1.services.safety.text_moderation import check_text

logger = logging.getLogger(__name__)
CircleLifecycleListener = Callable[[str, CircleResponse], Awaitable[None]]
_lifecycle_listeners: list[CircleLifecycleListener] = []


def register_circle_lifecycle_listener(listener: CircleLifecycleListener) -> None:
    if listener not in _lifecycle_listeners:
        _lifecycle_listeners.append(listener)


async def emit_circle_lifecycle(event: str, circle: CircleResponse) -> None:
    for listener in list(_lifecycle_listeners):
        await listener(event, circle)


async def _heartbeat_ttl() -> int:
    value = await get_config(ConfigKey.HEARTBEAT_TTL_SECONDS)
    return int(value) if isinstance(value, int) else 30


async def circle_max_size() -> int:
    value = await get_config(ConfigKey.CIRCLE_MAX_SIZE)
    return int(value) if isinstance(value, int) else 8


async def _should_record_circle(countries: list[str | None]) -> bool:
    raw = await get_config(ConfigKey.RECORDINGS_ENABLED)
    switches = RecordingSwitches.model_validate(raw)
    if not countries:
        return recording_enabled(switches, country=None, kind="circle")
    return any(recording_enabled(switches, country=country, kind="circle") for country in countries)


async def is_user_in_active_circle(user_id: UUID) -> bool:
    async with AsyncSessionLocal() as db:
        found = await db.scalar(
            select(CircleMember.id)
            .join(Circle, Circle.id == CircleMember.circle_id)
            .where(
                CircleMember.user_id == user_id,
                CircleMember.left_at.is_(None),
                Circle.state != "ended",
            )
            .limit(1)
        )
    return found is not None


async def _ensure_user_not_busy(user_id: UUID) -> None:
    if (
        await is_user_in_active_call(user_id)
        or await is_user_in_active_circle(user_id)
        or await redis_client.exists(caller_lock_key(user_id))
        or await redis_client.exists(callee_lock_key(user_id))
    ):
        raise HTTPException(409, detail="call.already_active")


async def build_circle_response(circle: Circle, members: list[CircleMember]) -> CircleResponse:
    cards = await get_profile_cards_by_ids([m.user_id for m in members])
    member_items: list[CircleMemberResponse] = []
    for member in members:
        card = cards.get(member.user_id)
        member_items.append(
            CircleMemberResponse(
                user_id=member.user_id,
                display_name=card.display_name if card is not None else "",
                avatar_id=card.avatar_id if card is not None else "avatar_01",
                role=cast(CircleMemberRole, member.role),
                joined_at=member.joined_at,
                muted=member.muted,
            )
        )
    return CircleResponse(
        id=circle.id,
        type=cast(CircleType, circle.type),
        title=circle.title,
        language=circle.language,
        state=cast(CircleState, circle.state),
        host_id=circle.host_id,
        max_size=circle.max_size,
        members=member_items,
        recorded=circle.recorded,
        created_at=circle.created_at,
    )


async def _load_active_members(circle_id: UUID) -> tuple[Circle | None, list[CircleMember]]:
    async with AsyncSessionLocal() as db:
        circle = await db.get(Circle, circle_id)
        if circle is None:
            return None, []
        members = list(
            (
                await db.scalars(
                    select(CircleMember)
                    .where(CircleMember.circle_id == circle_id, CircleMember.left_at.is_(None))
                    .order_by(asc(CircleMember.joined_at), asc(CircleMember.id))
                )
            ).all()
        )
    return circle, members


async def create_circle(
    host_id: UUID,
    body: CircleCreateRequest,
    *,
    extra_member_ids: list[UUID] | None = None,
    skip_busy_check_for: set[UUID] | None = None,
) -> CircleJoinResponse:
    errors: list[tuple[str, str]] = []
    cleaned_title: str | None = None
    if body.title is not None:
        cleaned_title = body.title.strip()
        if cleaned_title == "":
            cleaned_title = None
        elif len(cleaned_title) > 40:
            errors.append(("title", "circle.title_length"))
        else:
            verdict = await check_text(cleaned_title, TextKind.CIRCLE_TITLE)
            if not verdict.ok and verdict.code is not None:
                errors.append(("title", verdict.code))

    if body.language not in LANGUAGE_CODE_SET:
        errors.append(("language", "profile.unknown_language"))
    if errors:
        raise_validation_error(errors)

    skip = skip_busy_check_for or set()
    if host_id not in skip:
        await _ensure_user_not_busy(host_id)

    initial_ids = [host_id, *(uid for uid in (extra_member_ids or []) if uid != host_id)]
    cards = await get_profile_cards_by_ids(initial_ids)
    recorded = await _should_record_circle([cards[uid].country for uid in initial_ids if uid in cards])
    max_size = await circle_max_size()
    circle_id = uuid4()
    room_name = f"circle_{circle_id}"
    now = datetime.now(UTC)

    await get_media_provider().create_room(room_name, max_participants=max_size)

    async with AsyncSessionLocal.begin() as db:
        circle = Circle(
            id=circle_id,
            type=body.type,
            title=cleaned_title,
            language=body.language,
            state="active",
            host_id=host_id,
            max_size=max_size,
            room_name=room_name,
            recorded=recorded,
            created_at=now,
        )
        db.add(circle)
        await db.flush()

        members: list[CircleMember] = []
        for idx, uid in enumerate(initial_ids):
            member = CircleMember(
                id=uuid4(),
                circle_id=circle_id,
                user_id=uid,
                role="host" if idx == 0 else "member",
                muted=False,
                joined_at=now,
                removed_by_host=False,
            )
            db.add(member)
            members.append(member)
        await db.flush()
        db.expunge(circle)
        for member in members:
            db.expunge(member)

    ttl = await _heartbeat_ttl()
    for uid in initial_ids:
        await set_presence_activity(uid, state="in_circle", ttl_seconds=ttl)

    media_token = await get_media_provider().issue_token(
        room_name, host_id, ttl_seconds=settings.MEDIA_TOKEN_TTL_SECONDS
    )
    response = await build_circle_response(circle, members)
    await emit_circle_lifecycle("circle.created", response)
    return CircleJoinResponse(circle=response, media=media_token)


async def get_circle(circle_id: UUID, *, viewer_id: UUID) -> CircleResponse:
    circle, members = await _load_active_members(circle_id)
    if circle is None or not any(m.user_id == viewer_id for m in members):
        raise HTTPException(404, detail="not_found")
    return await build_circle_response(circle, members)


async def issue_circle_media_token(circle_id: UUID, *, user_id: UUID) -> MediaToken:
    circle, members = await _load_active_members(circle_id)
    if circle is None or circle.state == "ended" or not any(m.user_id == user_id for m in members):
        raise HTTPException(404, detail="not_found")
    return await get_media_provider().issue_token(
        circle.room_name, user_id, ttl_seconds=settings.MEDIA_TOKEN_TTL_SECONDS
    )


async def join_circle_member(
    circle_id: UUID,
    *,
    user_id: UUID,
    on_join_in_tx: Callable[[AsyncSession], Awaitable[None]] | None = None,
) -> CircleJoinResponse:
    """Add a user to an existing circle, enforcing neutral 409 circle.unavailable rules."""
    blocked_ids = await get_blocked_user_ids(user_id)
    now = datetime.now(UTC)
    already_member = False

    async with AsyncSessionLocal.begin() as db:
        circle = await db.get(Circle, circle_id, with_for_update=True)
        if circle is None:
            raise HTTPException(409, detail="circle.unavailable")

        members = list(
            (
                await db.scalars(
                    select(CircleMember)
                    .where(CircleMember.circle_id == circle_id, CircleMember.left_at.is_(None))
                    .order_by(asc(CircleMember.joined_at), asc(CircleMember.id))
                )
            ).all()
        )
        if any(m.user_id == user_id for m in members):
            already_member = True
        else:
            if not can_join_circle_state(cast(CircleState, circle.state)):
                raise HTTPException(409, detail="circle.unavailable")
            if len(members) >= circle.max_size:
                raise HTTPException(409, detail="circle.unavailable")
            if any(m.user_id in blocked_ids for m in members):
                raise HTTPException(409, detail="circle.unavailable")

            was_removed = await db.scalar(
                select(CircleMember.id)
                .where(
                    CircleMember.circle_id == circle_id,
                    CircleMember.user_id == user_id,
                    CircleMember.removed_by_host.is_(True),
                )
                .limit(1)
            )
            if was_removed is not None:
                raise HTTPException(409, detail="circle.unavailable")

            if (
                await is_user_in_active_call(user_id)
                or await is_user_in_active_circle(user_id)
                or await redis_client.exists(caller_lock_key(user_id))
                or await redis_client.exists(callee_lock_key(user_id))
            ):
                raise HTTPException(409, detail="call.already_active")

            if on_join_in_tx is not None:
                await on_join_in_tx(db)

            if circle.state == "forming":
                new_state, _ = transition_circle_state("forming", "active")
                circle.state = new_state

            new_member = CircleMember(
                id=uuid4(),
                circle_id=circle_id,
                user_id=user_id,
                role="member",
                muted=False,
                joined_at=now,
                removed_by_host=False,
            )
            db.add(new_member)
            await db.flush()
            members.append(new_member)

        db.expunge(circle)
        for member in members:
            db.expunge(member)

    response = await build_circle_response(circle, members)
    media_token = await get_media_provider().issue_token(
        circle.room_name, user_id, ttl_seconds=settings.MEDIA_TOKEN_TTL_SECONDS
    )

    if not already_member:
        ttl = await _heartbeat_ttl()
        await set_presence_activity(user_id, state="in_circle", ttl_seconds=ttl)
        joined_member = next(m for m in response.members if m.user_id == user_id)
        event_data = CircleMemberJoinedEventData(circle_id=circle.id, member=joined_member)
        for member in members:
            await publish_user_event(member.user_id, "circle.member_joined", event_data)
        await emit_circle_lifecycle("circle.member_joined", response)

    return CircleJoinResponse(circle=response, media=media_token)


async def leave_circle(circle_id: UUID, *, user_id: UUID, removed_by_host: bool = False) -> None:
    now = datetime.now(UTC)
    left_now = False
    new_host_id: UUID | None = None
    ended_now = False
    room_name: str | None = None
    remaining_user_ids: list[UUID] = []
    circle_snapshot: CircleResponse | None = None

    async with AsyncSessionLocal.begin() as db:
        circle = await db.get(Circle, circle_id, with_for_update=True)
        if circle is None:
            return
        members = list(
            (
                await db.scalars(
                    select(CircleMember)
                    .where(CircleMember.circle_id == circle_id, CircleMember.left_at.is_(None))
                    .order_by(asc(CircleMember.joined_at), asc(CircleMember.id))
                )
            ).all()
        )
        leaving = next((m for m in members if m.user_id == user_id), None)
        if leaving is None:
            return

        leaving.left_at = now
        if removed_by_host:
            leaving.removed_by_host = True
        left_now = True
        room_name = circle.room_name

        remaining = [m for m in members if m.user_id != user_id]
        remaining_user_ids = [m.user_id for m in remaining]

        if not remaining:
            if circle.state != "ended":
                new_state, _ = transition_circle_state(cast(CircleState, circle.state), "ended")
                circle.state = new_state
                circle.ended_at = now
                ended_now = True
        elif circle.host_id == user_id:
            next_host = choose_next_host([(m.user_id, m.joined_at) for m in remaining])
            if next_host is not None:
                circle.host_id = next_host
                new_host_id = next_host
                for m in remaining:
                    m.role = "host" if m.user_id == next_host else "member"

        await db.flush()
        db.expunge(circle)
        for m in remaining:
            db.expunge(m)
        circle_obj = circle
        remaining_members = remaining

    if not left_now:
        return

    ttl = await _heartbeat_ttl()
    await set_presence_activity(user_id, state="open", ttl_seconds=ttl)

    if room_name is not None:
        if ended_now:
            try:
                await get_media_provider().end_room(room_name)
            except Exception as exc:
                logger.warning("Failed to close circle room %s: %s", circle_id, type(exc).__name__)
        else:
            try:
                await get_media_provider().remove_participant(room_name, user_id)
            except Exception as exc:
                logger.warning(
                    "Failed to remove participant from circle %s: %s", circle_id, type(exc).__name__
                )

    left_event = CircleMemberLeftEventData(circle_id=circle_id, user_id=user_id)
    for uid in remaining_user_ids:
        await publish_user_event(uid, "circle.member_left", left_event)

    if new_host_id is not None:
        host_event = CircleHostChangedEventData(circle_id=circle_id, host_id=new_host_id)
        for uid in remaining_user_ids:
            await publish_user_event(uid, "circle.host_changed", host_event)

    circle_snapshot = await build_circle_response(circle_obj, remaining_members)
    if ended_now:
        ended_event = CircleEndedEventData(circle_id=circle_id)
        await publish_user_event(user_id, "circle.ended", ended_event)
        await emit_circle_lifecycle("circle.closed", circle_snapshot)
    else:
        await emit_circle_lifecycle("circle.member_left", circle_snapshot)


async def _on_user_suspended(user_id: UUID, _moderation_action_id: UUID | None) -> None:
    async with AsyncSessionLocal() as db:
        circle_ids = list(
            (
                await db.scalars(
                    select(CircleMember.circle_id)
                    .join(Circle, Circle.id == CircleMember.circle_id)
                    .where(
                        CircleMember.user_id == user_id,
                        CircleMember.left_at.is_(None),
                        Circle.state != "ended",
                    )
                )
            ).all()
        )
    for cid in circle_ids:
        await leave_circle(cid, user_id=user_id)


register_user_suspended_listener(_on_user_suspended)

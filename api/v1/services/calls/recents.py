"""Private per-user Recents list with 50-entry cap and bidirectional block cleanup (FR-RECENT-1..3)."""

from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import and_, delete, desc, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from api.core.errors import raise_validation_error
from api.core.pagination import decode_cursor, encode_cursor
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal
from api.v1.models.calls.call import Call
from api.v1.models.calls.recent import Recent
from api.v1.schemas.calls.recents import RecentAddRequest, RecentItem, RecentListResponse
from api.v1.schemas.safety.blocks import BlockSource
from api.v1.services.auth.sessions import is_user_visible
from api.v1.services.calls.requests import callee_lock_key
from api.v1.services.presence.store import read_presence_record
from api.v1.services.profiles.profile import get_profile_cards_by_ids
from api.v1.services.safety.blocks import (
    get_blocked_user_ids,
    is_blocked_either_way,
    register_block_created_listener,
)

MAX_RECENTS_PER_USER = 50


async def _is_user_open_and_available(user_id: UUID) -> bool:
    record = await read_presence_record(user_id)
    if record is None or record.state != "open":
        return False
    return not bool(await redis_client.exists(callee_lock_key(user_id)))


async def add_recent(user_id: UUID, body: RecentAddRequest) -> RecentItem:
    if user_id == body.user_id:
        raise_validation_error([("user_id", "recents.cannot_add_self")])
    if await is_blocked_either_way(user_id, body.user_id) or not await is_user_visible(body.user_id):
        raise HTTPException(404, detail="not_found")

    async with AsyncSessionLocal.begin() as db:
        call = await db.get(Call, body.call_id)
        if call is None or {call.caller_id, call.callee_id} != {user_id, body.user_id}:
            raise HTTPException(404, detail="not_found")

        last_call_at = call.ended_at or call.started_at
        stmt = (
            pg_insert(Recent)
            .values(
                id=uuid4(),
                user_id=user_id,
                other_user_id=body.user_id,
                call_id=call.id,
                last_call_at=last_call_at,
            )
            .on_conflict_do_update(
                constraint="uq_recents_user_other",
                set_={"call_id": call.id, "last_call_at": last_call_at},
            )
        )
        await db.execute(stmt)

        overflow_ids = list(
            (
                await db.scalars(
                    select(Recent.id)
                    .where(Recent.user_id == user_id)
                    .order_by(desc(Recent.last_call_at), desc(Recent.id))
                    .offset(MAX_RECENTS_PER_USER)
                )
            ).all()
        )
        if overflow_ids:
            await db.execute(delete(Recent).where(Recent.id.in_(overflow_ids)))

    cards = await get_profile_cards_by_ids([body.user_id])
    card = cards.get(body.user_id)
    is_open = await _is_user_open_and_available(body.user_id)
    return RecentItem(
        user_id=body.user_id,
        display_name=card.display_name if card is not None else "",
        avatar_id=card.avatar_id if card is not None else "avatar_01",
        last_call_at=last_call_at,
        is_open=is_open,
    )


async def list_recents(
    user_id: UUID,
    *,
    cursor: str | None = None,
    limit: int = 50,
) -> RecentListResponse:
    blocked_ids = await get_blocked_user_ids(user_id)
    stmt = (
        select(Recent)
        .where(Recent.user_id == user_id)
        .order_by(desc(Recent.last_call_at), desc(Recent.id))
        .limit(limit + 1)
    )
    if blocked_ids:
        stmt = stmt.where(Recent.other_user_id.not_in(blocked_ids))
    if cursor is not None:
        cursor_ts, cursor_id = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                Recent.last_call_at < cursor_ts,
                and_(Recent.last_call_at == cursor_ts, Recent.id < cursor_id),
            )
        )

    async with AsyncSessionLocal() as db:
        rows = list((await db.scalars(stmt)).all())

    has_more = len(rows) > limit
    page = rows[:limit]
    cards = await get_profile_cards_by_ids([row.other_user_id for row in page])

    items: list[RecentItem] = []
    for row in page:
        card = cards.get(row.other_user_id)
        is_open = await _is_user_open_and_available(row.other_user_id)
        items.append(
            RecentItem(
                user_id=row.other_user_id,
                display_name=card.display_name if card is not None else "",
                avatar_id=card.avatar_id if card is not None else "avatar_01",
                last_call_at=row.last_call_at,
                is_open=is_open,
            )
        )

    next_cursor = encode_cursor(page[-1].last_call_at, page[-1].id) if has_more and page else None
    return RecentListResponse(items=items, next_cursor=next_cursor)


async def remove_recent(user_id: UUID, other_user_id: UUID) -> None:
    async with AsyncSessionLocal.begin() as db:
        await db.execute(
            delete(Recent).where(Recent.user_id == user_id, Recent.other_user_id == other_user_id)
        )


async def _on_block_created(blocker_id: UUID, blocked_id: UUID, _source: BlockSource) -> None:
    async with AsyncSessionLocal.begin() as db:
        await db.execute(
            delete(Recent).where(
                or_(
                    and_(Recent.user_id == blocker_id, Recent.other_user_id == blocked_id),
                    and_(Recent.user_id == blocked_id, Recent.other_user_id == blocker_id),
                )
            )
        )


register_block_created_listener(_on_block_created)

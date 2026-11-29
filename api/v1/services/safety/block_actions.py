"""Permanent block creation and listing with audit logging (SAFE-2, TR-7)."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import and_, desc, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.actor import Actor
from api.core.errors import raise_validation_error
from api.core.pagination import decode_cursor, encode_cursor
from api.db.database import AsyncSessionLocal
from api.v1.models.safety.block import Block
from api.v1.schemas.admin.audit import AuditAction
from api.v1.schemas.safety.blocks import (
    BlockCreateResponse,
    BlockListItem,
    BlockListResponse,
    BlockSource,
)
from api.v1.services.admin import audit
from api.v1.services.auth.sessions import user_exists
from api.v1.services.profiles.profile import get_profile_cards_by_ids
from api.v1.services.safety.blocks import notify_block_created


async def ensure_block_in_tx(
    db: AsyncSession,
    *,
    blocker_id: UUID,
    blocked_id: UUID,
    source: BlockSource,
    call_id: UUID | None = None,
    circle_id: UUID | None = None,
) -> tuple[Block, bool]:
    """Insert a permanent block and audit entry inside an existing transaction.

    Returns ``(block, created)``. Safe under concurrent duplicate requests.
    """
    now = datetime.now(UTC)
    stmt = (
        pg_insert(Block)
        .values(
            id=uuid4(),
            blocker_id=blocker_id,
            blocked_id=blocked_id,
            source=source,
            call_id=call_id,
            circle_id=circle_id,
            created_at=now,
        )
        .on_conflict_do_nothing(constraint="uq_blocks_pair")
        .returning(Block.id)
    )
    inserted_id = await db.scalar(stmt)
    if inserted_id is not None:
        block = await db.get(Block, inserted_id)
        if block is None:  # pragma: no cover - defensive
            raise RuntimeError("safety.block_insert_failed")
        await audit.record(
            db,
            actor=Actor(type="user", id=blocker_id),
            action=AuditAction.USER_BLOCKED,
            target_type="user",
            target_id=blocked_id,
            metadata={
                "block_id": str(block.id),
                "source": source,
                "call_id": str(call_id) if call_id is not None else None,
                "circle_id": str(circle_id) if circle_id is not None else None,
            },
        )
        return block, True

    existing = await db.scalar(
        select(Block).where(Block.blocker_id == blocker_id, Block.blocked_id == blocked_id)
    )
    if existing is None:  # pragma: no cover - defensive
        raise RuntimeError("safety.block_missing_after_conflict")
    return existing, False


async def create_block(
    *,
    blocker_id: UUID,
    blocked_id: UUID,
    source: BlockSource | None = None,
    call_id: UUID | None = None,
    circle_id: UUID | None = None,
) -> tuple[BlockCreateResponse, bool]:
    if blocker_id == blocked_id:
        raise_validation_error([("user_id", "safety.cannot_block_self")])
    if not await user_exists(blocked_id):
        raise HTTPException(404, detail="not_found")

    resolved_source: BlockSource
    if source is not None:
        resolved_source = source
    elif call_id is not None:
        resolved_source = "call"
    elif circle_id is not None:
        resolved_source = "circle"
    else:
        resolved_source = "manual"

    async with AsyncSessionLocal.begin() as db:
        block, created = await ensure_block_in_tx(
            db,
            blocker_id=blocker_id,
            blocked_id=blocked_id,
            source=resolved_source,
            call_id=call_id,
            circle_id=circle_id,
        )

    await notify_block_created(blocker_id, blocked_id, resolved_source)
    return BlockCreateResponse(user_id=block.blocked_id, created_at=block.created_at), created


async def list_blocks(
    blocker_id: UUID,
    *,
    cursor: str | None = None,
    limit: int = 50,
) -> BlockListResponse:
    stmt = (
        select(Block)
        .where(Block.blocker_id == blocker_id)
        .order_by(desc(Block.created_at), desc(Block.id))
        .limit(limit + 1)
    )
    if cursor is not None:
        cursor_ts, cursor_id = decode_cursor(cursor)
        stmt = stmt.where(
            or_(
                Block.created_at < cursor_ts,
                and_(Block.created_at == cursor_ts, Block.id < cursor_id),
            )
        )

    async with AsyncSessionLocal() as db:
        rows = list((await db.scalars(stmt)).all())

    has_more = len(rows) > limit
    page = rows[:limit]
    cards = await get_profile_cards_by_ids([row.blocked_id for row in page])

    items: list[BlockListItem] = []
    for row in page:
        card = cards.get(row.blocked_id)
        items.append(
            BlockListItem(
                user_id=row.blocked_id,
                display_name=card.display_name if card is not None else "",
                avatar_id=card.avatar_id if card is not None else "avatar_01",
                created_at=row.created_at,
            )
        )

    next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if has_more and page else None
    return BlockListResponse(items=items, next_cursor=next_cursor)

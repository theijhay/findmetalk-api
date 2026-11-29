"""Block relationship lookup and event hooks (SAFE-2, FR-CLOUD-5)."""

from collections.abc import Awaitable, Callable
from uuid import UUID

from sqlalchemy import and_, or_, select

from api.db.database import AsyncSessionLocal
from api.v1.models.safety.block import Block
from api.v1.schemas.safety.blocks import BlockSource

BlockCreatedListener = Callable[[UUID, UUID, BlockSource], Awaitable[None]]
_block_created_listeners: list[BlockCreatedListener] = []


def register_block_created_listener(listener: BlockCreatedListener) -> None:
    if listener not in _block_created_listeners:
        _block_created_listeners.append(listener)


async def notify_block_created(blocker_id: UUID, blocked_id: UUID, source: BlockSource) -> None:
    for listener in list(_block_created_listeners):
        await listener(blocker_id, blocked_id, source)


async def get_blocked_user_ids(user_id: UUID) -> set[UUID]:
    """Return user ids in a block relationship (either direction) with user_id."""
    async with AsyncSessionLocal() as db:
        rows = (
            await db.execute(
                select(Block.blocker_id, Block.blocked_id).where(
                    or_(Block.blocker_id == user_id, Block.blocked_id == user_id)
                )
            )
        ).all()
    blocked: set[UUID] = set()
    for blocker_id, blocked_id in rows:
        blocked.add(blocked_id if blocker_id == user_id else blocker_id)
    return blocked


async def is_blocked_either_way(user_a: UUID, user_b: UUID) -> bool:
    """Return True if either user has blocked the other."""
    if user_a == user_b:
        return False
    async with AsyncSessionLocal() as db:
        found = await db.scalar(
            select(Block.id)
            .where(
                or_(
                    and_(Block.blocker_id == user_a, Block.blocked_id == user_b),
                    and_(Block.blocker_id == user_b, Block.blocked_id == user_a),
                )
            )
            .limit(1)
        )
    return found is not None

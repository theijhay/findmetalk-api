"""Block relationship lookup service (hook ready for #27 Block, FR-CLOUD-5)."""

from uuid import UUID


async def get_blocked_user_ids(user_id: UUID) -> set[UUID]:
    """Return user ids in a block relationship (either direction) with user_id."""
    _ = user_id
    return set()


async def is_blocked_either_way(user_a: UUID, user_b: UUID) -> bool:
    """Return True if either user has blocked the other."""
    if user_a == user_b:
        return False
    return user_b in await get_blocked_user_ids(user_a)

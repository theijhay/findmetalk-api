"""Private circle invite generation, listing, revocation, preview and join (FR-GRP-2)."""

import secrets
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import and_, asc, desc, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.auth_crypto import keyed_hash
from api.core.pagination import decode_cursor, encode_cursor
from api.db.database import AsyncSessionLocal
from api.utils.settings import settings
from api.v1.models.circles.circle import Circle, CircleMember
from api.v1.models.circles.invite import CircleInvite
from api.v1.schemas.circles.circles import CircleJoinResponse, CircleType
from api.v1.schemas.circles.invites import (
    CircleInviteCreateRequest,
    CircleInviteCreateResponse,
    CircleInviteItem,
    CircleInviteListResponse,
    CircleInvitePreviewResponse,
    CircleMemberPreview,
)
from api.v1.services.circles.circles import join_circle_member
from api.v1.services.profiles.profile import get_profile_cards_by_ids

# 32 unambiguous symbols * 14 chars = 70 bits of entropy (>= 60-bit requirement).
_INVITE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_INVITE_LENGTH = 14


def _generate_invite_code() -> str:
    return "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(_INVITE_LENGTH))


def _hash_invite_code(code: str) -> bytes:
    return keyed_hash("circle_invite", code.strip().upper().encode("utf-8"))


def _invite_link(code: str) -> str:
    return f"{settings.WEB_APP_URL.rstrip('/')}/c/{code}"


def _is_invite_valid(invite: CircleInvite, *, now: datetime) -> bool:
    if invite.revoked_at is not None:
        return False
    if invite.expires_at is not None and invite.expires_at <= now:
        return False
    if invite.max_uses is not None and invite.uses >= invite.max_uses:
        return False
    return True


async def _require_circle_host(db: AsyncSession, circle_id: UUID, actor_id: UUID) -> Circle:
    circle = await db.get(Circle, circle_id)
    if circle is None or circle.state == "ended":
        raise HTTPException(404, detail="not_found")
    if circle.host_id != actor_id:
        raise HTTPException(403, detail="forbidden")
    return circle


async def create_circle_invite(
    circle_id: UUID,
    host_id: UUID,
    body: CircleInviteCreateRequest,
) -> CircleInviteCreateResponse:
    now = datetime.now(UTC)
    expires_at = now + timedelta(hours=body.expires_in_hours) if body.expires_in_hours is not None else None
    code = _generate_invite_code()
    code_hash = _hash_invite_code(code)

    async with AsyncSessionLocal.begin() as db:
        await _require_circle_host(db, circle_id, host_id)
        invite = CircleInvite(
            id=uuid4(),
            circle_id=circle_id,
            created_by=host_id,
            code_hash=code_hash,
            expires_at=expires_at,
            max_uses=body.max_uses,
            uses=0,
            revoked_at=None,
            created_at=now,
        )
        db.add(invite)
        await db.flush()
        invite_id = invite.id

    return CircleInviteCreateResponse(
        id=invite_id,
        code=code,
        link=_invite_link(code),
        expires_at=expires_at,
        max_uses=body.max_uses,
        uses=0,
        revoked_at=None,
    )


async def list_circle_invites(
    circle_id: UUID,
    host_id: UUID,
    *,
    cursor: str | None = None,
    limit: int = 50,
) -> CircleInviteListResponse:
    async with AsyncSessionLocal() as db:
        await _require_circle_host(db, circle_id, host_id)
        stmt = (
            select(CircleInvite)
            .where(CircleInvite.circle_id == circle_id)
            .order_by(desc(CircleInvite.created_at), desc(CircleInvite.id))
            .limit(limit + 1)
        )
        if cursor is not None:
            cursor_ts, cursor_id = decode_cursor(cursor)
            stmt = stmt.where(
                or_(
                    CircleInvite.created_at < cursor_ts,
                    and_(CircleInvite.created_at == cursor_ts, CircleInvite.id < cursor_id),
                )
            )
        rows = list((await db.scalars(stmt)).all())

    has_more = len(rows) > limit
    page = rows[:limit]
    items = [
        CircleInviteItem(
            id=row.id,
            expires_at=row.expires_at,
            max_uses=row.max_uses,
            uses=row.uses,
            revoked_at=row.revoked_at,
        )
        for row in page
    ]
    next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if has_more and page else None
    return CircleInviteListResponse(items=items, next_cursor=next_cursor)


async def revoke_circle_invite(circle_id: UUID, invite_id: UUID, host_id: UUID) -> None:
    now = datetime.now(UTC)
    async with AsyncSessionLocal.begin() as db:
        await _require_circle_host(db, circle_id, host_id)
        invite = await db.get(CircleInvite, invite_id, with_for_update=True)
        if invite is None or invite.circle_id != circle_id:
            raise HTTPException(404, detail="not_found")
        if invite.revoked_at is None:
            invite.revoked_at = now


async def preview_circle_invite(code: str) -> CircleInvitePreviewResponse:
    now = datetime.now(UTC)
    code_hash = _hash_invite_code(code)

    async with AsyncSessionLocal() as db:
        invite = await db.scalar(select(CircleInvite).where(CircleInvite.code_hash == code_hash))
        if invite is None or not _is_invite_valid(invite, now=now):
            raise HTTPException(404, detail="circle.invite_invalid")
        circle = await db.get(Circle, invite.circle_id)
        if circle is None or circle.state == "ended":
            raise HTTPException(404, detail="circle.invite_invalid")
        members = list(
            (
                await db.scalars(
                    select(CircleMember)
                    .where(CircleMember.circle_id == circle.id, CircleMember.left_at.is_(None))
                    .order_by(asc(CircleMember.joined_at), asc(CircleMember.id))
                )
            ).all()
        )

    cards = await get_profile_cards_by_ids([m.user_id for m in members])
    previews = [
        CircleMemberPreview(
            display_name=cards[m.user_id].display_name if m.user_id in cards else "",
            avatar_id=cards[m.user_id].avatar_id if m.user_id in cards else "avatar_01",
        )
        for m in members
    ]
    return CircleInvitePreviewResponse(
        circle_id=circle.id,
        title=circle.title,
        type=cast(CircleType, circle.type),
        language=circle.language,
        member_count=len(members),
        members=previews,
        recorded=circle.recorded,
    )


async def join_circle_by_invite(code: str, *, user_id: UUID) -> CircleJoinResponse:
    now = datetime.now(UTC)
    code_hash = _hash_invite_code(code)

    async with AsyncSessionLocal() as db:
        invite = await db.scalar(select(CircleInvite).where(CircleInvite.code_hash == code_hash))
        if invite is None or not _is_invite_valid(invite, now=now):
            raise HTTPException(404, detail="circle.invite_invalid")
        invite_id = invite.id
        circle_id = invite.circle_id

    async def _consume_invite(db: AsyncSession) -> None:
        check_now = datetime.now(UTC)
        consumed_id = await db.scalar(
            update(CircleInvite)
            .where(
                CircleInvite.id == invite_id,
                CircleInvite.revoked_at.is_(None),
                or_(CircleInvite.expires_at.is_(None), CircleInvite.expires_at > check_now),
                or_(CircleInvite.max_uses.is_(None), CircleInvite.uses < CircleInvite.max_uses),
            )
            .values(uses=CircleInvite.uses + 1)
            .returning(CircleInvite.id)
        )
        if consumed_id is None:
            raise HTTPException(404, detail="circle.invite_invalid")

    return await join_circle_member(circle_id, user_id=user_id, on_join_in_tx=_consume_invite)

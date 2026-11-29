"""Single-use sign-up invite codes for invite-only mode (FR-AUTH-7)."""

import secrets
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import desc, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from api.core.auth_crypto import keyed_hash
from api.core.pagination import decode_cursor, encode_cursor
from api.db.database import AsyncSessionLocal
from api.utils.settings import settings
from api.v1.models.auth.auth import SignupInvite
from api.v1.schemas.auth.auth import InviteCreated, InviteListResponse, InviteSummary

_INVITE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def normalize_invite_code(code: str) -> str:
    return "".join(ch for ch in code.strip().upper() if ch.isalnum())


def generate_invite_code() -> str:
    raw = "".join(secrets.choice(_INVITE_ALPHABET) for _ in range(12))
    return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"


def invite_code_hash(code: str) -> bytes:
    return keyed_hash("invite", normalize_invite_code(code).encode("utf-8"))


def _invite_state(invite: SignupInvite) -> Literal["unused", "used"]:
    return "used" if invite.used_at is not None else "unused"


async def create_invite(user_id: UUID) -> InviteCreated:
    code = generate_invite_code()
    code_hash = invite_code_hash(code)
    async with AsyncSessionLocal.begin() as db:
        invite = SignupInvite(created_by=user_id, code_hash=code_hash)
        db.add(invite)
        await db.flush()
    link = f"{settings.WEB_APP_URL.rstrip('/')}/join?invite={code}"
    return InviteCreated(
        id=invite.id,
        code=code,
        link=link,
        state=_invite_state(invite),
        created_at=invite.created_at,
        used_at=invite.used_at,
    )


async def list_invites(user_id: UUID, *, cursor: str | None, limit: int) -> InviteListResponse:
    statement = (
        select(SignupInvite)
        .where(SignupInvite.created_by == user_id, SignupInvite.revoked_at.is_(None))
        .order_by(desc(SignupInvite.created_at), desc(SignupInvite.id))
    )
    if cursor is not None:
        cursor_ts, cursor_id = decode_cursor(cursor)
        statement = statement.where(
            or_(
                SignupInvite.created_at < cursor_ts,
                tuple_(SignupInvite.created_at, SignupInvite.id) < tuple_(cursor_ts, cursor_id),
            )
        )
    async with AsyncSessionLocal() as db:
        rows = list((await db.scalars(statement.limit(limit + 1))).all())

    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if has_more and page else None
    return InviteListResponse(
        items=[
            InviteSummary(
                id=row.id,
                state=_invite_state(row),
                created_at=row.created_at,
                used_at=row.used_at,
            )
            for row in page
        ],
        next_cursor=next_cursor,
    )


async def delete_invite(user_id: UUID, invite_id: UUID) -> None:
    async with AsyncSessionLocal.begin() as db:
        invite = await db.scalar(
            select(SignupInvite)
            .where(
                SignupInvite.id == invite_id,
                SignupInvite.created_by == user_id,
                SignupInvite.revoked_at.is_(None),
            )
            .with_for_update()
        )
        if invite is None:
            raise HTTPException(404, detail="not_found")
        invite.revoked_at = datetime.now(UTC)


async def claim_invite(
    session: AsyncSession, invite_code: str | None, *, now: datetime
) -> SignupInvite | None:
    """Lock and return an unused, non-revoked invite matching the supplied code, or None."""
    if not invite_code:
        return None
    normalized = normalize_invite_code(invite_code)
    if not normalized:
        return None
    code_hash = keyed_hash("invite", normalized.encode("utf-8"))
    invite = await session.scalar(
        select(SignupInvite)
        .where(
            SignupInvite.code_hash == code_hash,
            SignupInvite.used_at.is_(None),
            SignupInvite.revoked_at.is_(None),
        )
        .with_for_update()
    )
    if invite is None:
        return None
    invite.used_at = now
    return invite

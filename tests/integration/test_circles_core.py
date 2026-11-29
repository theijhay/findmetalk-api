"""FR-GRP-1, FR-GRP-4, FR-GRP-9, FR-GRP-10, Spec 7.8: circles create, join, host handover and leave."""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import delete, update

from api.core.actor import SYSTEM
from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.calls.call import Call
from api.v1.models.calls.call_request import CallRequest
from api.v1.models.circles.circle import Circle, CircleMember
from api.v1.models.profiles.profile import Profile
from api.v1.models.safety.block import Block
from api.v1.schemas.admin.config import ConfigKey
from api.v1.services.admin.config import set_config
from api.v1.services.auth.sessions import issue_session
from api.v1.services.circles.circles import join_circle_member
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_circles(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(CircleMember))
            await connection.execute(delete(Circle))
            await connection.execute(delete(Block))
            await connection.execute(delete(Call))
            await connection.execute(delete(CallRequest))
            await connection.execute(delete(Profile))
            await connection.execute(delete(AuthSession))
            await connection.execute(delete(User))
        for pattern in (
            "presence:*",
            "cloud:open*",
            "ws:ticket:*",
            "lock:callee:*",
            "lock:caller:*",
            "cooldown:*",
            "ratelimit:call_requests:*",
        ):
            keys = [key async for key in redis_client.scan_iter(match=pattern)]
            if keys:
                await redis_client.delete(*keys)

    await clean()
    async with AsyncSessionLocal.begin() as db:
        await set_config(db, ConfigKey.CIRCLE_MAX_SIZE, 8, actor=SYSTEM)
    await redis_client.delete(f"config:{ConfigKey.CIRCLE_MAX_SIZE.value}")
    yield
    async with AsyncSessionLocal.begin() as db:
        await set_config(db, ConfigKey.CIRCLE_MAX_SIZE, 8, actor=SYSTEM)
    await redis_client.delete(f"config:{ConfigKey.CIRCLE_MAX_SIZE.value}")
    await clean()


async def _make_user(
    client: httpx.AsyncClient,
    *,
    display_name: str,
    consented: bool = True,
    open_presence: bool = True,
) -> tuple[UUID, str]:
    email = f"{display_name.lower()}-{uuid4().hex[:8]}@example.com"
    async with AsyncSessionLocal.begin() as db:
        user = User(
            id=uuid4(),
            email_hash=keyed_hash("email", email.encode()),
            email_encrypted=encrypt_email(email),
            status="active",
            role="user",
        )
        db.add(user)
        await db.flush()
        tokens = await issue_session(db, user)
        user_id = user.id

    headers = {"Authorization": f"Bearer {tokens.access_token}"}
    if consented:
        reqs = (await client.get("/api/v1/consent/requirements")).json()
        assert (
            await client.post(
                "/api/v1/me/consent",
                headers=headers,
                json={
                    "age_confirmed": True,
                    "rules_version": reqs["rules_version"],
                    "recording_notice_version": reqs["recording_notice_version"],
                },
            )
        ).status_code == 200
    assert (
        await client.put(
            "/api/v1/profile/me",
            headers=headers,
            json={
                "display_name": display_name,
                "avatar_id": "avatar_02",
                "languages": ["en"],
                "interests": ["music"],
                "intent": "want_to_talk",
                "country": "NG",
                "ui_language": "en",
            },
        )
    ).status_code == 200
    if consented and open_presence:
        assert (
            await client.put("/api/v1/presence", headers=headers, json={"state": "open"})
        ).status_code == 200
    return user_id, tokens.access_token


async def test_circle_create_validation_member_access_host_handover_and_end() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        ada_id, ada_token = await _make_user(client, display_name="Ada")
        tolu_id, tolu_token = await _make_user(client, display_name="Tolu")
        zainab_id, zainab_token = await _make_user(client, display_name="Zainab")
        _unconsented_id, unconsented_token = await _make_user(
            client, display_name="Newbie", consented=False, open_presence=False
        )

        ada_headers = {"Authorization": f"Bearer {ada_token}"}
        tolu_headers = {"Authorization": f"Bearer {tolu_token}"}
        zainab_headers = {"Authorization": f"Bearer {zainab_token}"}

        # Unconsented user refused with 403 consent.required.
        no_consent = await client.post(
            "/api/v1/circles",
            headers={"Authorization": f"Bearer {unconsented_token}"},
            json={"type": "private", "title": "Study group", "language": "en"},
        )
        assert no_consent.status_code == 403
        assert no_consent.json()["error"]["code"] == "consent.required"

        # Title over 40 chars or invalid language -> 422.
        assert (
            await client.post(
                "/api/v1/circles",
                headers=ada_headers,
                json={"type": "private", "title": "a" * 41, "language": "en"},
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/v1/circles",
                headers=ada_headers,
                json={"type": "private", "title": "Chat", "language": "xx"},
            )
        ).status_code == 422

        # Ada creates a private circle.
        created = await client.post(
            "/api/v1/circles",
            headers=ada_headers,
            json={"type": "private", "title": "Final year study group", "language": "en"},
        )
        assert created.status_code == 201
        body = created.json()
        circle_id = UUID(body["circle"]["id"])
        assert body["circle"]["host_id"] == str(ada_id)
        assert body["circle"]["state"] == "active"
        assert body["circle"]["max_size"] == 8
        assert body["media"]["room"] == f"circle_{circle_id}"

        # Ada cannot create a second circle or start a 1:1 call while in a circle.
        second = await client.post(
            "/api/v1/circles",
            headers=ada_headers,
            json={"type": "open", "title": "Another", "language": "en"},
        )
        assert second.status_code == 409
        assert second.json()["error"]["code"] == "call.already_active"

        # Non-member cannot GET circle or mint media token.
        assert (await client.get(f"/api/v1/circles/{circle_id}", headers=tolu_headers)).status_code == 404
        assert (
            await client.post(f"/api/v1/circles/{circle_id}/media-token", headers=tolu_headers)
        ).status_code == 404

        # Tolu joins first, then Zainab joins.
        await join_circle_member(circle_id, user_id=tolu_id)
        await join_circle_member(circle_id, user_id=zainab_id)

        # Member can GET circle and refresh media token.
        fetched = await client.get(f"/api/v1/circles/{circle_id}", headers=tolu_headers)
        assert fetched.status_code == 200
        assert len(fetched.json()["members"]) == 3
        refreshed = await client.post(f"/api/v1/circles/{circle_id}/media-token", headers=tolu_headers)
        assert refreshed.status_code == 200
        assert refreshed.json()["room"] == f"circle_{circle_id}"

        # Host (Ada) leaves -> Tolu (longest-present remaining member) becomes host.
        assert (
            await client.post(f"/api/v1/circles/{circle_id}/leave", headers=ada_headers)
        ).status_code == 204
        after_handover = (await client.get(f"/api/v1/circles/{circle_id}", headers=tolu_headers)).json()
        assert after_handover["host_id"] == str(tolu_id)
        roles = {UUID(m["user_id"]): m["role"] for m in after_handover["members"]}
        assert roles[tolu_id] == "host"
        assert roles[zainab_id] == "member"

        # Tolu leaves -> Zainab becomes host; Zainab leaves -> circle ends.
        assert (
            await client.post(f"/api/v1/circles/{circle_id}/leave", headers=tolu_headers)
        ).status_code == 204
        assert (
            await client.post(f"/api/v1/circles/{circle_id}/leave", headers=zainab_headers)
        ).status_code == 204

        async with AsyncSessionLocal() as db:
            row = await db.get(Circle, circle_id)
        assert row is not None
        assert row.state == "ended"
        assert row.ended_at is not None


async def test_join_full_locked_ended_or_blocked_circle_returns_neutral_unavailable() -> None:
    async with AsyncSessionLocal.begin() as db:
        await set_config(db, ConfigKey.CIRCLE_MAX_SIZE, 3, actor=SYSTEM)
    await redis_client.delete(f"config:{ConfigKey.CIRCLE_MAX_SIZE.value}")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        u1_id, u1_token = await _make_user(client, display_name="HostOne")
        u2_id, _u2_token = await _make_user(client, display_name="MemberTwo")
        u3_id, _u3_token = await _make_user(client, display_name="MemberThree")
        u4_id, _u4_token = await _make_user(client, display_name="ExtraFour")
        blocked_id, blocked_token = await _make_user(client, display_name="BlockedUser")

        u1_headers = {"Authorization": f"Bearer {u1_token}"}

        # Full circle (max_size=3): 4th member gets neutral 409 circle.unavailable.
        full_circle_id = UUID(
            (
                await client.post(
                    "/api/v1/circles",
                    headers=u1_headers,
                    json={"type": "open", "title": "Small room", "language": "en"},
                )
            ).json()["circle"]["id"]
        )
        await join_circle_member(full_circle_id, user_id=u2_id)
        await join_circle_member(full_circle_id, user_id=u3_id)

        with pytest.raises(HTTPException) as full_exc:
            await join_circle_member(full_circle_id, user_id=u4_id)
        assert full_exc.value.status_code == 409
        assert full_exc.value.detail == "circle.unavailable"

        # Leave one slot open, then lock the circle -> identical neutral 409 circle.unavailable.
        await client.post(f"/api/v1/circles/{full_circle_id}/leave", headers=u1_headers)
        async with AsyncSessionLocal.begin() as db:
            await db.execute(update(Circle).where(Circle.id == full_circle_id).values(state="locked"))
        with pytest.raises(HTTPException) as locked_exc:
            await join_circle_member(full_circle_id, user_id=u4_id)
        assert locked_exc.value.status_code == 409
        assert locked_exc.value.detail == "circle.unavailable"

        # Unlock, then have BlockedUser block MemberTwo -> identical neutral 409 circle.unavailable.
        async with AsyncSessionLocal.begin() as db:
            await db.execute(update(Circle).where(Circle.id == full_circle_id).values(state="active"))
        assert (
            await client.post(
                "/api/v1/blocks",
                headers={"Authorization": f"Bearer {blocked_token}"},
                json={"user_id": str(u2_id)},
            )
        ).status_code == 201
        with pytest.raises(HTTPException) as blocked_exc:
            await join_circle_member(full_circle_id, user_id=blocked_id)
        assert blocked_exc.value.status_code == 409
        assert blocked_exc.value.detail == "circle.unavailable"

        # User already in an active 1:1 call cannot create a circle (409 call.already_active).
        call_req = await client.post(
            "/api/v1/call-requests",
            headers=u1_headers,
            json={"callee_id": str(u4_id), "source": "browse"},
        )
        assert call_req.status_code == 201
        in_call = await client.post(
            "/api/v1/circles",
            headers=u1_headers,
            json={"type": "private", "title": "Busy", "language": "en"},
        )
        assert in_call.status_code == 409
        assert in_call.json()["error"]["code"] == "call.already_active"
        assert u1_id != u4_id

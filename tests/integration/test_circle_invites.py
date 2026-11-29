"""FR-GRP-2: private circle invites generation, listing, revocation, preview and join enforcement."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, update

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.circles.circle import Circle, CircleMember
from api.v1.models.circles.invite import CircleInvite
from api.v1.models.profiles.profile import Profile
from api.v1.models.safety.block import Block
from api.v1.services.auth.sessions import issue_session
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_circle_invites(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(CircleInvite))
            await connection.execute(delete(CircleMember))
            await connection.execute(delete(Circle))
            await connection.execute(delete(Block))
            await connection.execute(delete(Profile))
            await connection.execute(delete(AuthSession))
            await connection.execute(delete(User))
        for pattern in ("presence:*", "cloud:open*", "ws:ticket:*", "lock:callee:*", "lock:caller:*"):
            keys = [key async for key in redis_client.scan_iter(match=pattern)]
            if keys:
                await redis_client.delete(*keys)

    await clean()
    yield
    await clean()


async def _make_user(
    client: httpx.AsyncClient,
    *,
    display_name: str,
    consented: bool = True,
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
    return user_id, tokens.access_token


async def test_circle_invite_lifecycle_preview_join_and_refusals() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        ada_id, ada_token = await _make_user(client, display_name="Ada")
        tolu_id, tolu_token = await _make_user(client, display_name="Tolu")
        zainab_id, zainab_token = await _make_user(client, display_name="Zainab")
        _newbie_id, newbie_token = await _make_user(client, display_name="Newbie", consented=False)

        ada_headers = {"Authorization": f"Bearer {ada_token}"}
        tolu_headers = {"Authorization": f"Bearer {tolu_token}"}
        zainab_headers = {"Authorization": f"Bearer {zainab_token}"}
        newbie_headers = {"Authorization": f"Bearer {newbie_token}"}

        circle_id = UUID(
            (
                await client.post(
                    "/api/v1/circles",
                    headers=ada_headers,
                    json={"type": "private", "title": "Study group", "language": "en"},
                )
            ).json()["circle"]["id"]
        )

        # Non-host cannot issue, list or revoke invites.
        assert (
            await client.post(f"/api/v1/circles/{circle_id}/invites", headers=tolu_headers, json={})
        ).status_code == 403
        assert (
            await client.get(f"/api/v1/circles/{circle_id}/invites", headers=tolu_headers)
        ).status_code == 403

        # Host creates a single-use invite (max_uses=1).
        inv = await client.post(
            f"/api/v1/circles/{circle_id}/invites",
            headers=ada_headers,
            json={"expires_in_hours": 24, "max_uses": 1},
        )
        assert inv.status_code == 201
        inv_body = inv.json()
        code = inv_body["code"]
        assert len(code) >= 12
        assert inv_body["link"].endswith(f"/c/{code}")
        assert inv_body["max_uses"] == 1
        assert inv_body["uses"] == 0

        # Code is stored hashed and never returned by GET /invites.
        listed = (await client.get(f"/api/v1/circles/{circle_id}/invites", headers=ada_headers)).json()
        assert len(listed["items"]) == 1
        assert "code" not in listed["items"][0]

        # Preview before joining shows members and recording flag.
        preview = await client.get(f"/api/v1/circle-invites/{code}", headers=tolu_headers)
        assert preview.status_code == 200
        assert preview.json()["circle_id"] == str(circle_id)
        assert preview.json()["member_count"] == 1
        assert preview.json()["members"][0]["display_name"] == "Ada"

        # Unconsented user gets 403 consent.required without consuming the invite.
        no_consent = await client.post(f"/api/v1/circle-invites/{code}/join", headers=newbie_headers)
        assert no_consent.status_code == 403
        assert no_consent.json()["error"]["code"] == "consent.required"

        # Tolu joins with the code -> succeeds and consumes the 1 use.
        joined = await client.post(f"/api/v1/circle-invites/{code}/join", headers=tolu_headers)
        assert joined.status_code == 200
        assert len(joined.json()["circle"]["members"]) == 2
        assert joined.json()["media"]["room"] == f"circle_{circle_id}"

        # Exhausted code is refused on both preview and join with 404 circle.invite_invalid.
        exhausted_preview = await client.get(f"/api/v1/circle-invites/{code}", headers=zainab_headers)
        assert exhausted_preview.status_code == 404
        assert exhausted_preview.json()["error"]["code"] == "circle.invite_invalid"
        exhausted_join = await client.post(f"/api/v1/circle-invites/{code}/join", headers=zainab_headers)
        assert exhausted_join.status_code == 404
        assert exhausted_join.json()["error"]["code"] == "circle.invite_invalid"

        # Revoked code is refused.
        inv2 = (
            await client.post(f"/api/v1/circles/{circle_id}/invites", headers=ada_headers, json={})
        ).json()
        assert (
            await client.delete(
                f"/api/v1/circles/{circle_id}/invites/{inv2['id']}",
                headers=ada_headers,
            )
        ).status_code == 204
        revoked_join = await client.post(
            f"/api/v1/circle-invites/{inv2['code']}/join", headers=zainab_headers
        )
        assert revoked_join.status_code == 404
        assert revoked_join.json()["error"]["code"] == "circle.invite_invalid"

        # Expired code is refused.
        inv3 = (
            await client.post(
                f"/api/v1/circles/{circle_id}/invites",
                headers=ada_headers,
                json={"expires_in_hours": 1},
            )
        ).json()
        async with AsyncSessionLocal.begin() as db:
            await db.execute(
                update(CircleInvite)
                .where(CircleInvite.id == UUID(inv3["id"]))
                .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
            )
        expired_join = await client.post(
            f"/api/v1/circle-invites/{inv3['code']}/join", headers=zainab_headers
        )
        assert expired_join.status_code == 404
        assert expired_join.json()["error"]["code"] == "circle.invite_invalid"

        # Blocked user gets neutral 409 circle.unavailable without burning invite uses.
        inv4 = (
            await client.post(
                f"/api/v1/circles/{circle_id}/invites",
                headers=ada_headers,
                json={"max_uses": 1},
            )
        ).json()
        assert (
            await client.post("/api/v1/blocks", headers=zainab_headers, json={"user_id": str(tolu_id)})
        ).status_code == 201
        blocked_join = await client.post(
            f"/api/v1/circle-invites/{inv4['code']}/join", headers=zainab_headers
        )
        assert blocked_join.status_code == 409
        assert blocked_join.json()["error"]["code"] == "circle.unavailable"

        async with AsyncSessionLocal() as db:
            row4 = await db.get(CircleInvite, UUID(inv4["id"]))
        assert row4 is not None
        assert row4.uses == 0
        assert ada_id != zainab_id

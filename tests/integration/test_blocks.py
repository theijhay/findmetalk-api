"""SAFE-2, FR-CALL-8, FR-CLOUD-5, TR-7: permanent mutual blocks across cloud, profiles, calls and audit."""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, select

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.admin.audit import AuditLog
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.calls.call import Call
from api.v1.models.calls.call_request import CallRequest
from api.v1.models.profiles.profile import Profile
from api.v1.models.safety.block import Block
from api.v1.schemas.admin.audit import AuditAction
from api.v1.services.auth.sessions import issue_session
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_blocks(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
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
    yield
    await clean()


async def _make_open_user(
    client: httpx.AsyncClient,
    *,
    display_name: str,
    avatar_id: str = "avatar_01",
    languages: list[str] | None = None,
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
    reqs = (await client.get("/api/v1/consent/requirements")).json()
    consent = await client.post(
        "/api/v1/me/consent",
        headers=headers,
        json={
            "age_confirmed": True,
            "rules_version": reqs["rules_version"],
            "recording_notice_version": reqs["recording_notice_version"],
        },
    )
    assert consent.status_code == 200
    profile = await client.put(
        "/api/v1/profile/me",
        headers=headers,
        json={
            "display_name": display_name,
            "avatar_id": avatar_id,
            "languages": languages or ["en"],
            "interests": ["music"],
            "intent": "want_to_talk",
            "country": "NG",
            "ui_language": "en",
        },
    )
    assert profile.status_code == 200
    opened = await client.put("/api/v1/presence", headers=headers, json={"state": "open"})
    assert opened.status_code == 200
    return user_id, tokens.access_token


async def test_block_hides_both_directions_across_cloud_profiles_calls_and_quick_match() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        alice_id, alice_token = await _make_open_user(client, display_name="Alice", avatar_id="avatar_01")
        bob_id, bob_token = await _make_open_user(client, display_name="Bob", avatar_id="avatar_07")
        carol_id, _carol_token = await _make_open_user(client, display_name="Carol", avatar_id="avatar_02")

        alice_headers = {"Authorization": f"Bearer {alice_token}"}
        bob_headers = {"Authorization": f"Bearer {bob_token}"}

        # Self-block and missing user validation.
        self_block = await client.post(
            "/api/v1/blocks", headers=alice_headers, json={"user_id": str(alice_id)}
        )
        assert self_block.status_code == 422
        assert self_block.json()["error"]["code"] == "validation_failed"

        missing = await client.post("/api/v1/blocks", headers=alice_headers, json={"user_id": str(uuid4())})
        assert missing.status_code == 404
        assert missing.json()["error"]["code"] == "not_found"

        # Alice blocks Bob -> 201 created, then idempotent -> 200.
        first = await client.post("/api/v1/blocks", headers=alice_headers, json={"user_id": str(bob_id)})
        assert first.status_code == 201
        first_body = first.json()
        assert first_body["user_id"] == str(bob_id)

        second = await client.post("/api/v1/blocks", headers=alice_headers, json={"user_id": str(bob_id)})
        assert second.status_code == 200
        assert second.json() == first_body

        # Audit log written once with source=manual.
        async with AsyncSessionLocal() as db:
            audits = list(
                (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.actor_id == alice_id,
                            AuditLog.action == AuditAction.USER_BLOCKED.value,
                            AuditLog.target_id == bob_id,
                        )
                    )
                ).all()
            )
        assert len(audits) == 1
        assert audits[0].details["source"] == "manual"

        # GET /blocks lists Bob for Alice (with display_name and avatar_id), empty for Bob.
        alice_blocks = (await client.get("/api/v1/blocks", headers=alice_headers)).json()
        assert len(alice_blocks["items"]) == 1
        assert alice_blocks["items"][0]["user_id"] == str(bob_id)
        assert alice_blocks["items"][0]["display_name"] == "Bob"
        assert alice_blocks["items"][0]["avatar_id"] == "avatar_07"
        assert alice_blocks["next_cursor"] is None

        bob_blocks = (await client.get("/api/v1/blocks", headers=bob_headers)).json()
        assert bob_blocks["items"] == []

        # Cloud feed hides each other in both directions (Carol still visible).
        alice_cloud_ids = [
            item["user_id"]
            for item in (await client.get("/api/v1/cloud", headers=alice_headers)).json()["items"]
        ]
        assert str(bob_id) not in alice_cloud_ids
        assert str(carol_id) in alice_cloud_ids

        bob_cloud_ids = [
            item["user_id"]
            for item in (await client.get("/api/v1/cloud", headers=bob_headers)).json()["items"]
        ]
        assert str(alice_id) not in bob_cloud_ids
        assert str(carol_id) in bob_cloud_ids

        # Profile cards 404 in both directions.
        assert (await client.get(f"/api/v1/profiles/{bob_id}", headers=alice_headers)).status_code == 404
        assert (await client.get(f"/api/v1/profiles/{alice_id}", headers=bob_headers)).status_code == 404

        # Direct call requests return neutral 409 call.unavailable in both directions.
        call_ab = await client.post(
            "/api/v1/call-requests",
            headers=alice_headers,
            json={"callee_id": str(bob_id), "source": "browse"},
        )
        assert call_ab.status_code == 409
        assert call_ab.json()["error"]["code"] == "call.unavailable"

        call_ba = await client.post(
            "/api/v1/call-requests",
            headers=bob_headers,
            json={"callee_id": str(alice_id), "source": "browse"},
        )
        assert call_ba.status_code == 409
        assert call_ba.json()["error"]["code"] == "call.unavailable"

        # Quick match from Bob skips Alice and matches Carol instead.
        qm = await client.post("/api/v1/call-requests/quick-match", headers=bob_headers, json={})
        assert qm.status_code == 201
        assert qm.json()["callee_id"] == str(carol_id)


async def test_block_mid_call_ends_call_with_reason_blocked_and_paginates_list() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        alice_id, alice_token = await _make_open_user(client, display_name="Alice")
        bob_id, bob_token = await _make_open_user(client, display_name="Bob")
        carol_id, _carol_token = await _make_open_user(client, display_name="Carol")

        alice_headers = {"Authorization": f"Bearer {alice_token}"}
        bob_headers = {"Authorization": f"Bearer {bob_token}"}

        # Start an active 1:1 call between Alice and Bob.
        req = await client.post(
            "/api/v1/call-requests",
            headers=alice_headers,
            json={"callee_id": str(bob_id), "source": "browse"},
        )
        assert req.status_code == 201
        request_id = req.json()["id"]

        accepted = await client.post(f"/api/v1/call-requests/{request_id}/accept", headers=bob_headers)
        assert accepted.status_code == 200
        call_id = accepted.json()["call"]["id"]

        # Bob blocks Alice mid-call -> call ends immediately with reason="blocked".
        blocked = await client.post(
            "/api/v1/blocks",
            headers=bob_headers,
            json={"user_id": str(alice_id), "call_id": call_id},
        )
        assert blocked.status_code == 201

        async with AsyncSessionLocal() as db:
            call_row = await db.get(Call, UUID(call_id))
            block_row = await db.scalar(
                select(Block).where(Block.blocker_id == bob_id, Block.blocked_id == alice_id)
            )
        assert call_row is not None
        assert call_row.ended_at is not None
        assert call_row.end_reason == "blocked"
        assert block_row is not None
        assert block_row.source == "call"
        assert block_row.call_id == UUID(call_id)

        # Pagination: Bob also blocks Carol, fetch limit=1 then cursor.
        second_block = await client.post(
            "/api/v1/blocks", headers=bob_headers, json={"user_id": str(carol_id)}
        )
        assert second_block.status_code == 201

        page1 = (await client.get("/api/v1/blocks?limit=1", headers=bob_headers)).json()
        assert len(page1["items"]) == 1
        assert page1["items"][0]["user_id"] == str(carol_id)
        assert page1["next_cursor"] is not None

        page2 = (
            await client.get(f"/api/v1/blocks?limit=1&cursor={page1['next_cursor']}", headers=bob_headers)
        ).json()
        assert len(page2["items"]) == 1
        assert page2["items"][0]["user_id"] == str(alice_id)
        assert page2["next_cursor"] is None

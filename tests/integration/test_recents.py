"""FR-RECENT-1..FR-RECENT-3: Recents list, 50-entry cap, live open state and bidirectional block cleanup."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.calls.call import Call
from api.v1.models.calls.call_request import CallRequest
from api.v1.models.calls.recent import Recent
from api.v1.models.profiles.profile import Profile
from api.v1.models.safety.block import Block
from api.v1.services.auth.sessions import issue_session
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_recents(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(Recent))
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


async def _make_user(
    client: httpx.AsyncClient,
    *,
    display_name: str,
    avatar_id: str = "avatar_01",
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
                "avatar_id": avatar_id,
                "languages": ["en"],
                "interests": ["music"],
                "intent": "want_to_talk",
                "country": "NG",
                "ui_language": "en",
            },
        )
    ).status_code == 200
    if open_presence:
        assert (
            await client.put("/api/v1/presence", headers=headers, json={"state": "open"})
        ).status_code == 200
    return user_id, tokens.access_token


async def _seed_completed_call(caller_id: UUID, callee_id: UUID, *, ended_at: datetime) -> UUID:
    req_id = uuid4()
    call_id = uuid4()
    started_at = ended_at - timedelta(minutes=2)
    async with AsyncSessionLocal.begin() as db:
        db.add(
            CallRequest(
                id=req_id,
                caller_id=caller_id,
                callee_id=callee_id,
                source="browse",
                state="accepted",
                created_at=started_at,
                expires_at=started_at + timedelta(seconds=20),
                resolved_at=started_at,
            )
        )
        await db.flush()
        db.add(
            Call(
                id=call_id,
                request_id=req_id,
                caller_id=caller_id,
                callee_id=callee_id,
                room_name=f"call-{call_id}",
                started_at=started_at,
                ended_at=ended_at,
                end_reason="hangup_caller",
                recorded=False,
            )
        )
    return call_id


async def test_recents_add_open_state_delete_and_bidirectional_block_removal() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        alice_id, alice_token = await _make_user(client, display_name="Alice", avatar_id="avatar_01")
        bob_id, bob_token = await _make_user(client, display_name="Bob", avatar_id="avatar_07")
        carol_id, _carol_token = await _make_user(client, display_name="Carol", avatar_id="avatar_03")

        alice_headers = {"Authorization": f"Bearer {alice_token}"}
        bob_headers = {"Authorization": f"Bearer {bob_token}"}

        call_ab = await _seed_completed_call(alice_id, bob_id, ended_at=datetime.now(UTC))

        # Validation: self add -> 422; unrelated call -> 404.
        assert (
            await client.post(
                "/api/v1/recents",
                headers=alice_headers,
                json={"user_id": str(alice_id), "call_id": str(call_ab)},
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/v1/recents",
                headers=alice_headers,
                json={"user_id": str(carol_id), "call_id": str(call_ab)},
            )
        ).status_code == 404

        # Both Alice and Bob add each other to Recents.
        added_a = await client.post(
            "/api/v1/recents",
            headers=alice_headers,
            json={"user_id": str(bob_id), "call_id": str(call_ab)},
        )
        assert added_a.status_code == 201
        assert added_a.json()["user_id"] == str(bob_id)
        assert added_a.json()["display_name"] == "Bob"
        assert added_a.json()["avatar_id"] == "avatar_07"
        assert added_a.json()["is_open"] is True

        added_b = await client.post(
            "/api/v1/recents",
            headers=bob_headers,
            json={"user_id": str(alice_id), "call_id": str(call_ab)},
        )
        assert added_b.status_code == 201
        assert added_b.json()["is_open"] is True

        # Calling a recent with source="recents" succeeds while open.
        call_req = await client.post(
            "/api/v1/call-requests",
            headers=alice_headers,
            json={"callee_id": str(bob_id), "source": "recents"},
        )
        assert call_req.status_code == 201
        # While Bob has a ringing incoming request, is_open is False (busy).
        busy_list = (await client.get("/api/v1/recents", headers=alice_headers)).json()
        assert busy_list["items"][0]["is_open"] is False

        assert (
            await client.post(
                f"/api/v1/call-requests/{call_req.json()['id']}/cancel",
                headers=alice_headers,
            )
        ).status_code == 204

        # When Bob closes presence, is_open becomes False.
        assert (await client.delete("/api/v1/presence", headers=bob_headers)).status_code == 204
        closed_list = (await client.get("/api/v1/recents", headers=alice_headers)).json()
        assert closed_list["items"][0]["is_open"] is False

        # Blocking removes recents in BOTH directions.
        assert (
            await client.post("/api/v1/blocks", headers=alice_headers, json={"user_id": str(bob_id)})
        ).status_code == 201
        assert (await client.get("/api/v1/recents", headers=alice_headers)).json()["items"] == []
        assert (await client.get("/api/v1/recents", headers=bob_headers)).json()["items"] == []

        # Manual DELETE /recents/{user_id} works cleanly.
        call_ac = await _seed_completed_call(alice_id, carol_id, ended_at=datetime.now(UTC))
        assert (
            await client.post(
                "/api/v1/recents",
                headers=alice_headers,
                json={"user_id": str(carol_id), "call_id": str(call_ac)},
            )
        ).status_code == 201
        assert (await client.delete(f"/api/v1/recents/{carol_id}", headers=alice_headers)).status_code == 204
        assert (await client.get("/api/v1/recents", headers=alice_headers)).json()["items"] == []


async def test_recents_capped_at_50_and_ordered_newest_first() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        alice_id, alice_token = await _make_user(client, display_name="Alice")
        alice_headers = {"Authorization": f"Bearer {alice_token}"}

        base_time = datetime.now(UTC) - timedelta(hours=2)
        partner_ids: list[UUID] = []

        # Create 51 partners and calls in chronological order; 51st drops the oldest (index 0).
        async with AsyncSessionLocal.begin() as db:
            for idx in range(51):
                uid = uuid4()
                email = f"partner-{idx}-{uid.hex[:6]}@example.com"
                db.add(
                    User(
                        id=uid,
                        email_hash=keyed_hash("email", email.encode()),
                        email_encrypted=encrypt_email(email),
                        status="active",
                        role="user",
                    )
                )
                db.add(
                    Profile(
                        user_id=uid,
                        display_name=f"Partner {idx:02d}",
                        avatar_id="avatar_02",
                        languages=["en"],
                        interests=["music"],
                        intent="want_to_talk",
                        country="NG",
                        show_country=False,
                        intent_visibility="everyone",
                        photo_visibility="card",
                        hide_recents=False,
                        ui_language="en",
                    )
                )
                partner_ids.append(uid)

        for idx, partner_id in enumerate(partner_ids):
            call_id = await _seed_completed_call(
                alice_id,
                partner_id,
                ended_at=base_time + timedelta(seconds=idx * 10),
            )
            resp = await client.post(
                "/api/v1/recents",
                headers=alice_headers,
                json={"user_id": str(partner_id), "call_id": str(call_id)},
            )
            assert resp.status_code == 201

        # Verify cap of 50, newest first, oldest (partner 0) dropped.
        all_resp = (await client.get("/api/v1/recents?limit=50", headers=alice_headers)).json()
        assert len(all_resp["items"]) == 50
        assert all_resp["next_cursor"] is None
        returned_ids = [UUID(item["user_id"]) for item in all_resp["items"]]
        assert partner_ids[0] not in returned_ids
        assert returned_ids[0] == partner_ids[50]
        assert returned_ids[-1] == partner_ids[1]

        # Verify cursor pagination returns exact order across pages.
        page1 = (await client.get("/api/v1/recents?limit=20", headers=alice_headers)).json()
        assert len(page1["items"]) == 20
        assert page1["next_cursor"] is not None
        page2 = (
            await client.get(f"/api/v1/recents?limit=20&cursor={page1['next_cursor']}", headers=alice_headers)
        ).json()
        assert len(page2["items"]) == 20
        assert page2["next_cursor"] is not None
        page3 = (
            await client.get(f"/api/v1/recents?limit=20&cursor={page2['next_cursor']}", headers=alice_headers)
        ).json()
        assert len(page3["items"]) == 10
        assert page3["next_cursor"] is None
        paginated_ids = [
            UUID(item["user_id"]) for item in (*page1["items"], *page2["items"], *page3["items"])
        ]
        assert paginated_ids == returned_ids

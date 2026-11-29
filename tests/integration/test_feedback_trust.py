"""Spec 7.6, SAFE-5: private post-call feedback, zero user exposure, quick-match and guardrail impact."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, select

from api.core.actor import SYSTEM
from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.calls.call import Call
from api.v1.models.calls.call_request import CallRequest
from api.v1.models.calls.feedback import CallFeedback
from api.v1.models.calls.recent import Recent
from api.v1.models.profiles.profile import Profile
from api.v1.models.safety.block import Block
from api.v1.models.safety.report import Report
from api.v1.schemas.admin.config import ConfigKey
from api.v1.services.admin.config import set_config
from api.v1.services.auth.sessions import issue_session
from api.v1.services.calls.feedback import trust_score
from api.v1.services.calls.guardrails import effective_burst_limit
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_feedback(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(CallFeedback))
            await connection.execute(delete(Recent))
            await connection.execute(delete(Report))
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
        await set_config(db, ConfigKey.REQUEST_BURST_PER_HOUR, 30, actor=SYSTEM)
    await redis_client.delete(f"config:{ConfigKey.REQUEST_BURST_PER_HOUR.value}")
    yield
    async with AsyncSessionLocal.begin() as db:
        await set_config(db, ConfigKey.REQUEST_BURST_PER_HOUR, 30, actor=SYSTEM)
    await redis_client.delete(f"config:{ConfigKey.REQUEST_BURST_PER_HOUR.value}")
    await clean()


async def _make_open_user(client: httpx.AsyncClient, *, display_name: str) -> tuple[UUID, str]:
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
                "avatar_id": "avatar_01",
                "languages": ["en"],
                "interests": ["music"],
                "intent": "want_to_talk",
                "country": "NG",
                "ui_language": "en",
            },
        )
    ).status_code == 200
    assert (await client.put("/api/v1/presence", headers=headers, json={"state": "open"})).status_code == 200
    return user_id, tokens.access_token


async def _seed_call(caller_id: UUID, callee_id: UUID, *, duration_seconds: int) -> UUID:
    req_id = uuid4()
    call_id = uuid4()
    ended_at = datetime.now(UTC)
    started_at = ended_at - timedelta(seconds=duration_seconds)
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


async def test_feedback_upsert_is_private_and_never_exposed_to_users() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        alice_id, alice_token = await _make_open_user(client, display_name="Alice")
        bob_id, bob_token = await _make_open_user(client, display_name="Bob")
        _carol_id, carol_token = await _make_open_user(client, display_name="Carol")

        alice_headers = {"Authorization": f"Bearer {alice_token}"}
        bob_headers = {"Authorization": f"Bearer {bob_token}"}
        carol_headers = {"Authorization": f"Bearer {carol_token}"}

        call_id = await _seed_call(alice_id, bob_id, duration_seconds=120)

        # Non-participant gets 404; invalid rating gets 422.
        assert (
            await client.put(
                f"/api/v1/calls/{call_id}/feedback",
                headers=carol_headers,
                json={"rating": "down"},
            )
        ).status_code == 404
        assert (
            await client.put(
                f"/api/v1/calls/{call_id}/feedback",
                headers=alice_headers,
                json={"rating": "meh"},
            )
        ).status_code == 422

        # Alice rates up, then updates to down (idempotent replacement).
        first = await client.put(
            f"/api/v1/calls/{call_id}/feedback",
            headers=alice_headers,
            json={"rating": "up"},
        )
        assert first.status_code == 204
        second = await client.put(
            f"/api/v1/calls/{call_id}/feedback",
            headers=alice_headers,
            json={"rating": "down"},
        )
        assert second.status_code == 204

        async with AsyncSessionLocal() as db:
            rows = list((await db.scalars(select(CallFeedback).where(CallFeedback.call_id == call_id))).all())
        assert len(rows) == 1
        assert rows[0].from_user_id == alice_id
        assert rows[0].about_user_id == bob_id
        assert rows[0].rating == "down"

        # Add Bob to Alice's recents so we check all user-facing endpoints for zero leakage.
        assert (
            await client.post(
                "/api/v1/recents",
                headers=alice_headers,
                json={"user_id": str(bob_id), "call_id": str(call_id)},
            )
        ).status_code == 201

        for endpoint, headers in (
            (f"/api/v1/calls/{call_id}", bob_headers),
            (f"/api/v1/calls/{call_id}", alice_headers),
            (f"/api/v1/profiles/{bob_id}", alice_headers),
            ("/api/v1/cloud", alice_headers),
            ("/api/v1/recents", alice_headers),
            ("/api/v1/me", bob_headers),
        ):
            payload = (await client.get(endpoint, headers=headers)).text.lower()
            assert "trust_score" not in payload
            assert "feedback" not in payload
            assert '"rating"' not in payload


async def test_trust_signals_influence_quick_match_and_guardrails() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        caller_id, caller_token = await _make_open_user(client, display_name="Caller")
        low_trust_id, _low_token = await _make_open_user(client, display_name="LowTrust")
        high_trust_id, _high_token = await _make_open_user(client, display_name="HighTrust")
        rater_id, rater_token = await _make_open_user(client, display_name="Rater")

        caller_headers = {"Authorization": f"Bearer {caller_token}"}
        rater_headers = {"Authorization": f"Bearer {rater_token}"}

        # Close Rater so quick match only chooses between LowTrust and HighTrust.
        assert (await client.delete("/api/v1/presence", headers=rater_headers)).status_code == 204

        # Give LowTrust short calls + down ratings + a report so trust_score drops below 0.5.
        for _ in range(2):
            short_call_id = await _seed_call(rater_id, low_trust_id, duration_seconds=10)
            assert (
                await client.put(
                    f"/api/v1/calls/{short_call_id}/feedback",
                    headers=rater_headers,
                    json={"rating": "down"},
                )
            ).status_code == 204

        async with AsyncSessionLocal.begin() as db:
            db.add(
                Report(
                    id=uuid4(),
                    reporter_id=rater_id,
                    reported_user_id=low_trust_id,
                    reason="harassment",
                    priority="normal",
                    status="open",
                )
            )

        low_score = await trust_score(low_trust_id)
        high_score = await trust_score(high_trust_id)
        assert low_score < 0.5
        assert high_score == 1.0

        # Guardrails tighten burst limit for LowTrust compared to HighTrust.
        assert await effective_burst_limit(low_trust_id) < await effective_burst_limit(high_trust_id)

        # Quick match prefers HighTrust over otherwise identical LowTrust.
        qm = await client.post("/api/v1/call-requests/quick-match", headers=caller_headers, json={})
        assert qm.status_code == 201
        assert UUID(qm.json()["callee_id"]) == high_trust_id
        assert caller_id != high_trust_id

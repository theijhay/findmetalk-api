"""Spec 7.3: Quick match endpoint ranking, source attribution and guardrail/block exclusions."""

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.calls.call_request import CallRequest
from api.v1.models.profiles.profile import Profile
from api.v1.models.profiles.settings import UserPrivacySettings
from api.v1.services.auth.sessions import issue_session
from api.v1.services.calls import quick_match as quick_match_service
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_state(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(CallRequest))
            await connection.execute(delete(UserPrivacySettings))
            await connection.execute(delete(Profile))
            await connection.execute(delete(AuthSession))
            await connection.execute(delete(User))
        for pattern in (
            "presence:*",
            "cloud:open*",
            "lock:callee:*",
            "lock:caller:*",
            "cooldown:*",
            "ratelimit:call_requests:*",
        ):
            keys = [key async for key in redis_client.scan_iter(match=pattern)]
            if keys:
                await redis_client.delete(*keys)

    await clean()
    try:
        yield
    finally:
        await clean()


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def create_open_person(
    client: httpx.AsyncClient,
    *,
    name: str,
    languages: list[str],
    interests: list[str],
    country: str | None = None,
    show_country: bool = False,
) -> tuple[User, dict[str, str]]:
    email = f"{uuid4().hex}@example.com"
    async with AsyncSessionLocal.begin() as db:
        user = User(email_encrypted=encrypt_email(email), email_hash=keyed_hash("email", email.encode()))
        db.add(user)
        await db.flush()
        pair = await issue_session(db, user)
    headers = {"Authorization": f"Bearer {pair.access_token}"}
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
                "display_name": name,
                "avatar_id": "avatar_02",
                "languages": languages,
                "interests": interests,
                "intent": "want_to_talk",
                "country": country,
                "ui_language": "en",
            },
        )
    ).status_code == 200
    if show_country:
        assert (
            await client.patch("/api/v1/me/settings", headers=headers, json={"show_country": True})
        ).status_code == 200
    assert (await client.put("/api/v1/presence", headers=headers, json={})).status_code == 200
    return user, headers


async def test_quick_match_picks_best_candidate_and_skips_blocked_and_cooled_down(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Spec 7.3: quick match picks highest-ranked eligible user and records source=quick_match."""
    caller, caller_headers = await create_open_person(
        client, name="Caller", languages=["en", "yo"], interests=["music", "books"]
    )
    blocked_best, _ = await create_open_person(
        client, name="BlockedBest", languages=["en", "yo"], interests=["music", "books"]
    )
    best_eligible, best_headers = await create_open_person(
        client, name="BestEligible", languages=["en", "yo"], interests=["music"]
    )
    second_eligible, _ = await create_open_person(
        client, name="Second", languages=["en"], interests=["books"]
    )

    async def fake_blocked(uid: UUID) -> set[UUID]:
        return {blocked_best.id} if uid == caller.id else set()

    monkeypatch.setattr(quick_match_service, "get_blocked_user_ids", fake_blocked)

    first = await client.post(
        "/api/v1/call-requests/quick-match",
        headers=caller_headers,
        json={"filters": {"language": "yo", "country": None}},
    )
    assert first.status_code == 201
    body = first.json()
    assert body["source"] == "quick_match"
    assert body["callee_id"] == str(best_eligible.id)

    # BestEligible skips caller -> recall cooldown excludes BestEligible next time.
    assert (
        await client.post(f"/api/v1/call-requests/{body['id']}/skip", headers=best_headers)
    ).status_code == 204

    no_yo_left = await client.post(
        "/api/v1/call-requests/quick-match",
        headers=caller_headers,
        json={"filters": {"language": "yo", "country": None}},
    )
    assert no_yo_left.status_code == 409
    assert no_yo_left.json()["error"]["code"] == "call.no_one_available"

    # Without language filter, falls through to Second.
    fallback = await client.post(
        "/api/v1/call-requests/quick-match",
        headers=caller_headers,
        json={"filters": {"language": None, "country": None}},
    )
    assert fallback.status_code == 201
    assert fallback.json()["callee_id"] == str(second_eligible.id)
    assert fallback.json()["source"] == "quick_match"

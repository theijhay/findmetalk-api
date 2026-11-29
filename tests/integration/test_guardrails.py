"""FR-CALL-5, SAFE-6: invisible recall cooldown and hourly burst guardrails from runtime config."""

import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete

from api.core.actor import SYSTEM
from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.admin.config import ConfigEntry
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.calls.call_request import CallRequest
from api.v1.models.profiles.profile import Profile
from api.v1.schemas.admin.config import ConfigKey
from api.v1.services.admin.config import set_config
from api.v1.services.auth.sessions import issue_session
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_guardrails(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(CallRequest))
            await connection.execute(delete(Profile))
            await connection.execute(delete(AuthSession))
            await connection.execute(delete(User))
            await connection.execute(
                delete(ConfigEntry).where(
                    ConfigEntry.key.in_(
                        [
                            ConfigKey.RECALL_COOLDOWN_SECONDS.value,
                            ConfigKey.REQUEST_BURST_PER_HOUR.value,
                        ]
                    )
                )
            )
        for pattern in (
            "presence:*",
            "cloud:open*",
            "lock:callee:*",
            "lock:caller:*",
            "cooldown:*",
            "ratelimit:call_requests:*",
            f"config:{ConfigKey.RECALL_COOLDOWN_SECONDS.value}",
            f"config:{ConfigKey.REQUEST_BURST_PER_HOUR.value}",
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


async def create_user(
    client: httpx.AsyncClient, *, name: str, open_presence: bool = True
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
                "languages": ["en"],
                "interests": ["music"],
                "intent": "want_to_talk",
                "country": None,
                "ui_language": "en",
            },
        )
    ).status_code == 200
    if open_presence:
        assert (await client.put("/api/v1/presence", headers=headers, json={})).status_code == 200
    return user, headers


async def test_skip_cooldown_is_invisible_and_follows_runtime_config(
    client: httpx.AsyncClient,
) -> None:
    """FR-CALL-5, SAFE-6: post-skip cooldown matches normal unavailable response and reads runtime config."""
    _, caller_headers = await create_user(client, name="Caller")
    callee, callee_headers = await create_user(client, name="Callee")
    offline, _ = await create_user(client, name="Offline", open_presence=False)

    # Set a short 2-second cooldown via runtime config without deploy.
    async with AsyncSessionLocal.begin() as db:
        await set_config(db, ConfigKey.RECALL_COOLDOWN_SECONDS, 2, actor=SYSTEM)
    await redis_client.delete(f"config:{ConfigKey.RECALL_COOLDOWN_SECONDS.value}")

    req = (
        await client.post(
            "/api/v1/call-requests",
            headers=caller_headers,
            json={"callee_id": str(callee.id), "source": "browse"},
        )
    ).json()
    assert (
        await client.post(f"/api/v1/call-requests/{req['id']}/skip", headers=callee_headers)
    ).status_code == 204

    guarded = await client.post(
        "/api/v1/call-requests",
        headers=caller_headers,
        json={"callee_id": str(callee.id), "source": "browse"},
    )
    normal_unavail = await client.post(
        "/api/v1/call-requests",
        headers=caller_headers,
        json={"callee_id": str(offline.id), "source": "browse"},
    )
    assert guarded.status_code == normal_unavail.status_code == 409
    assert guarded.json()["error"]["code"] == normal_unavail.json()["error"]["code"] == "call.unavailable"
    assert set(guarded.json()["error"]) == set(normal_unavail.json()["error"])

    # After cooldown expires, calling works again.
    await asyncio.sleep(2.1)
    retry = await client.post(
        "/api/v1/call-requests",
        headers=caller_headers,
        json={"callee_id": str(callee.id), "source": "browse"},
    )
    assert retry.status_code == 201


async def test_burst_cap_reads_runtime_config_and_returns_neutral_unavailable(
    client: httpx.AsyncClient,
) -> None:
    """FR-CALL-5, SAFE-6: hourly burst cap changes via runtime config and never leaks limit copy."""
    _, caller_headers = await create_user(client, name="Caller")
    callees = [await create_user(client, name=f"Callee{i}") for i in range(3)]

    async with AsyncSessionLocal.begin() as db:
        await set_config(db, ConfigKey.REQUEST_BURST_PER_HOUR, 2, actor=SYSTEM)
    await redis_client.delete(f"config:{ConfigKey.REQUEST_BURST_PER_HOUR.value}")

    for idx in range(2):
        res = await client.post(
            "/api/v1/call-requests",
            headers=caller_headers,
            json={"callee_id": str(callees[idx][0].id), "source": "browse"},
        )
        assert res.status_code == 201
        assert (
            await client.post(f"/api/v1/call-requests/{res.json()['id']}/cancel", headers=caller_headers)
        ).status_code == 204

    third = await client.post(
        "/api/v1/call-requests",
        headers=caller_headers,
        json={"callee_id": str(callees[2][0].id), "source": "browse"},
    )
    assert third.status_code == 409
    assert third.json()["error"]["code"] == "call.unavailable"

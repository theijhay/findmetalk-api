"""FR-AUTH-2, SAFE-1, SAFE-8, REC-2: consent persistence, version bumps and route gating."""

from collections.abc import AsyncIterator
from typing import Annotated
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI
from sqlalchemy import delete, update

from api.core.actor import SYSTEM
from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.errors import install_error_handlers
from api.core.middleware import RequestContextMiddleware
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.admin.config import ConfigEntry
from api.v1.models.auth.auth import User
from api.v1.schemas.admin.config import ConfigKey
from api.v1.schemas.auth.auth import TokenPair
from api.v1.services.admin.config import set_config
from api.v1.services.auth.dependencies import get_consented_user
from api.v1.services.auth.sessions import issue_session
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_consent_config(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(
                delete(ConfigEntry).where(
                    ConfigEntry.key.in_(
                        [ConfigKey.RULES_VERSION.value, ConfigKey.RECORDING_NOTICE_VERSION.value]
                    )
                )
            )
        await redis_client.delete(
            f"config:{ConfigKey.RULES_VERSION.value}",
            f"config:{ConfigKey.RECORDING_NOTICE_VERSION.value}",
        )

    await clean()
    try:
        yield
    finally:
        await clean()


@pytest.fixture
async def account(migrated_database: None) -> AsyncIterator[User]:
    email = f"{uuid4().hex}@example.com"
    async with AsyncSessionLocal.begin() as db:
        user = User(email_encrypted=encrypt_email(email), email_hash=keyed_hash("email", email.encode()))
        db.add(user)
    try:
        yield user
    finally:
        async with AsyncSessionLocal.begin() as db:
            stored = await db.get(User, user.id)
            if stored is not None:
                await db.delete(stored)


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def auth_headers(user: User) -> dict[str, str]:
    async with AsyncSessionLocal.begin() as db:
        pair: TokenPair = await issue_session(db, user)
    return {"Authorization": f"Bearer {pair.access_token}"}


def _gated_app() -> FastAPI:
    gated = FastAPI()
    gated.add_middleware(RequestContextMiddleware)
    install_error_handlers(gated)

    @gated.post("/gated")
    async def protected_action(user: Annotated[User, Depends(get_consented_user)]) -> dict[str, str]:
        return {"user_id": str(user.id)}

    return gated


async def test_public_requirements_returns_defaults_and_reflects_runtime_config(
    client: httpx.AsyncClient,
) -> None:
    """FR-AUTH-2, SAFE-1: consent requirements are public and read versions from runtime config."""
    response = await client.get("/api/v1/consent/requirements")
    assert response.status_code == 200
    assert response.json() == {
        "minimum_age": 18,
        "rules_version": "1",
        "recording_notice_version": "1",
    }

    async with AsyncSessionLocal.begin() as db:
        await set_config(db, ConfigKey.RULES_VERSION, "2", actor=SYSTEM)
        await set_config(db, ConfigKey.RECORDING_NOTICE_VERSION, "3", actor=SYSTEM)
    await redis_client.delete(
        f"config:{ConfigKey.RULES_VERSION.value}",
        f"config:{ConfigKey.RECORDING_NOTICE_VERSION.value}",
    )

    updated = await client.get("/api/v1/consent/requirements")
    assert updated.status_code == 200
    assert updated.json() == {
        "minimum_age": 18,
        "rules_version": "2",
        "recording_notice_version": "3",
    }


async def test_accept_consent_persists_versions_and_is_idempotent(
    account: User, client: httpx.AsyncClient
) -> None:
    """FR-AUTH-2, SAFE-1, SAFE-8, REC-2: accepting consent updates /me and keeps the initial timestamp."""
    headers = await auth_headers(account)

    before = await client.get("/api/v1/me", headers=headers)
    assert before.status_code == 200
    assert before.json()["needs_acceptance"] is True
    assert before.json()["age_confirmed_at"] is None

    accepted = await client.post(
        "/api/v1/me/consent",
        headers=headers,
        json={"age_confirmed": True, "rules_version": "1", "recording_notice_version": "1"},
    )
    assert accepted.status_code == 200
    body = accepted.json()
    assert body["needs_acceptance"] is False
    assert body["age_confirmed_at"] is not None
    assert body["rules_version_accepted"] == "1"
    assert body["recording_notice_version_accepted"] == "1"

    repeated = await client.post(
        "/api/v1/me/consent",
        headers=headers,
        json={"age_confirmed": True, "rules_version": "1", "recording_notice_version": "1"},
    )
    assert repeated.status_code == 200
    assert repeated.json() == body

    after = await client.get("/api/v1/me", headers=headers)
    assert after.status_code == 200
    assert after.json() == body


async def test_consent_validation_outdated_versions_and_suspended_accounts(
    account: User, client: httpx.AsyncClient
) -> None:
    """FR-AUTH-2, SAFE-1: false age confirmation is 422, outdated version is 409, suspended is 403."""
    headers = await auth_headers(account)

    unconfirmed = await client.post(
        "/api/v1/me/consent",
        headers=headers,
        json={"age_confirmed": False, "rules_version": "1", "recording_notice_version": "1"},
    )
    assert unconfirmed.status_code == 422
    assert unconfirmed.json()["error"]["code"] == "validation_failed"
    assert unconfirmed.json()["error"]["fields"] == [
        {"field": "age_confirmed", "code": "consent.age_required"}
    ]

    for payload in (
        {"age_confirmed": True, "rules_version": "old", "recording_notice_version": "1"},
        {"age_confirmed": True, "rules_version": "1", "recording_notice_version": "old"},
    ):
        outdated = await client.post("/api/v1/me/consent", headers=headers, json=payload)
        assert outdated.status_code == 409
        assert outdated.json()["error"]["code"] == "consent.version_outdated"

    async with AsyncSessionLocal.begin() as db:
        await db.execute(update(User).where(User.id == account.id).values(status="suspended"))
    suspended = await client.post(
        "/api/v1/me/consent",
        headers=headers,
        json={"age_confirmed": True, "rules_version": "1", "recording_notice_version": "1"},
    )
    assert suspended.status_code == 403
    assert suspended.json()["error"]["code"] == "account.suspended"


@pytest.mark.parametrize(
    ("bumped_key", "rules_version", "recording_version"),
    [
        (ConfigKey.RULES_VERSION, "2", "1"),
        (ConfigKey.RECORDING_NOTICE_VERSION, "1", "2"),
    ],
)
async def test_consent_dependency_blocks_until_accepted_and_after_version_bump(
    account: User,
    client: httpx.AsyncClient,
    bumped_key: ConfigKey,
    rules_version: str,
    recording_version: str,
) -> None:
    """FR-AUTH-2, SAFE-1, SAFE-8, REC-2: consent gate blocks until accepted and after version bumps."""
    headers = await auth_headers(account)
    gated = _gated_app()

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gated), base_url="http://test") as http:
        blocked = await http.post("/gated", headers=headers)
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "consent.required"

        first_accept = await client.post(
            "/api/v1/me/consent",
            headers=headers,
            json={"age_confirmed": True, "rules_version": "1", "recording_notice_version": "1"},
        )
        assert first_accept.status_code == 200
        first_age_ts = first_accept.json()["age_confirmed_at"]

        allowed = await http.post("/gated", headers=headers)
        assert allowed.status_code == 200
        assert allowed.json() == {"user_id": str(account.id)}

        async with AsyncSessionLocal.begin() as db:
            await set_config(db, bumped_key, "2", actor=SYSTEM)
        await redis_client.delete(f"config:{bumped_key.value}")

        me_after_bump = await client.get("/api/v1/me", headers=headers)
        assert me_after_bump.status_code == 200
        assert me_after_bump.json()["needs_acceptance"] is True

        blocked_again = await http.post("/gated", headers=headers)
        assert blocked_again.status_code == 403
        assert blocked_again.json()["error"]["code"] == "consent.required"

        stale_reaccept = await client.post(
            "/api/v1/me/consent",
            headers=headers,
            json={"age_confirmed": True, "rules_version": "1", "recording_notice_version": "1"},
        )
        assert stale_reaccept.status_code == 409
        assert stale_reaccept.json()["error"]["code"] == "consent.version_outdated"

        reaccepted = await client.post(
            "/api/v1/me/consent",
            headers=headers,
            json={
                "age_confirmed": True,
                "rules_version": rules_version,
                "recording_notice_version": recording_version,
            },
        )
        assert reaccepted.status_code == 200
        assert reaccepted.json()["needs_acceptance"] is False
        assert reaccepted.json()["age_confirmed_at"] == first_age_ts

        allowed_again = await http.post("/gated", headers=headers)
        assert allowed_again.status_code == 200

"""Spec 8.7: per-user privacy settings and visibility enforcement on ProfileCard."""

from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.profiles.profile import Profile
from api.v1.models.profiles.settings import UserPrivacySettings
from api.v1.services.auth.sessions import issue_session
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_state(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(UserPrivacySettings))
            await connection.execute(delete(Profile))
            await connection.execute(delete(AuthSession))
            await connection.execute(delete(User))

    await clean()
    try:
        yield
    finally:
        await clean()


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        yield http


async def create_user_headers() -> tuple[User, dict[str, str]]:
    email = f"{uuid4().hex}@example.com"
    async with AsyncSessionLocal.begin() as db:
        user = User(email_encrypted=encrypt_email(email), email_hash=keyed_hash("email", email.encode()))
        db.add(user)
        await db.flush()
        pair = await issue_session(db, user)
    return user, {"Authorization": f"Bearer {pair.access_token}"}


async def test_privacy_settings_defaults_partial_patch_and_card_enforcement(
    client: httpx.AsyncClient,
) -> None:
    """Spec 8.7: privacy defaults apply before profile creation and control what others receive."""
    owner, owner_headers = await create_user_headers()
    _, viewer_headers = await create_user_headers()

    defaults = await client.get("/api/v1/me/settings", headers=owner_headers)
    assert defaults.status_code == 200
    assert defaults.json() == {
        "show_country": False,
        "intent_visibility": "everyone",
        "photo_visibility": "card",
        "hide_recents": False,
    }

    await client.put(
        "/api/v1/profile/me",
        headers=owner_headers,
        json={
            "display_name": "Tolu",
            "avatar_id": "avatar_07",
            "languages": ["en", "yo"],
            "interests": ["music"],
            "intent": "happy_to_listen",
            "country": "NG",
            "ui_language": "en",
        },
    )

    before = (await client.get(f"/api/v1/profiles/{owner.id}", headers=viewer_headers)).json()
    assert before["country"] is None
    assert before["intent"] == "happy_to_listen"

    show_country = await client.patch(
        "/api/v1/me/settings", headers=owner_headers, json={"show_country": True}
    )
    assert show_country.status_code == 200
    assert show_country.json() == {
        "show_country": True,
        "intent_visibility": "everyone",
        "photo_visibility": "card",
        "hide_recents": False,
    }

    after_country = (await client.get(f"/api/v1/profiles/{owner.id}", headers=viewer_headers)).json()
    assert after_country["country"] == "NG"
    assert after_country["intent"] == "happy_to_listen"

    hide_intent = await client.patch(
        "/api/v1/me/settings",
        headers=owner_headers,
        json={"intent_visibility": "nobody", "photo_visibility": "hidden", "hide_recents": True},
    )
    assert hide_intent.status_code == 200
    assert hide_intent.json() == {
        "show_country": True,
        "intent_visibility": "nobody",
        "photo_visibility": "hidden",
        "hide_recents": True,
    }

    after_hide = (await client.get(f"/api/v1/profiles/{owner.id}", headers=viewer_headers)).json()
    assert after_hide["country"] == "NG"
    assert after_hide["intent"] is None


async def test_privacy_settings_reject_invalid_values_and_nulls(client: httpx.AsyncClient) -> None:
    """Spec 8.7: invalid enum values, unknown fields and explicit nulls return 422."""
    _, headers = await create_user_headers()

    for bad_payload in (
        {"show_country": "yes"},
        {"show_country": None},
        {"intent_visibility": "friends"},
        {"photo_visibility": "orb"},
        {"unknown_key": True},
    ):
        res = await client.patch("/api/v1/me/settings", headers=headers, json=bad_payload)
        assert res.status_code == 422, bad_payload
        assert res.json()["error"]["code"] == "validation_failed"

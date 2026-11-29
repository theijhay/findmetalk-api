"""FR-PROF-1 to FR-PROF-5: profile CRUD, field validation, has_profile and country privacy."""

from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import delete, update

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.db.database import AsyncSessionLocal, engine
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.profiles.profile import Profile
from api.v1.services.auth.sessions import issue_session
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_profiles(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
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


async def test_public_profile_options_endpoint(client: httpx.AsyncClient) -> None:
    """FR-PROF-2, FR-PROF-3: GET /profile/options is public and returns curated options."""
    res = await client.get("/api/v1/profile/options")
    assert res.status_code == 200
    body = res.json()
    assert body["intents"] == ["want_to_talk", "happy_to_listen"]
    assert body["ui_languages"] == ["en", "pcm", "yo", "ha", "ig", "fr"]
    assert any(a["id"] == "avatar_02" for a in body["avatars"])
    assert any(i["id"] == "music" for i in body["interests"])


async def test_profile_crud_updates_has_profile_and_hides_country_until_opted_in(
    client: httpx.AsyncClient,
) -> None:
    """FR-PROF-1 to FR-PROF-5: create/update profile, flip /me.has_profile, hide country by default."""
    owner, owner_headers = await create_user_headers()
    _, viewer_headers = await create_user_headers()

    missing = await client.get("/api/v1/profile/me", headers=owner_headers)
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "profile.not_created"

    me_before = await client.get("/api/v1/me", headers=owner_headers)
    assert me_before.json()["has_profile"] is False

    created = await client.put(
        "/api/v1/profile/me",
        headers=owner_headers,
        json={
            "display_name": "  Ada  ",
            "avatar_id": "avatar_02",
            "languages": ["en", "fr"],
            "interests": ["books", "music"],
            "intent": "want_to_talk",
            "country": "ng",
            "ui_language": "en",
        },
    )
    assert created.status_code == 200
    profile_me = created.json()
    assert profile_me["user_id"] == str(owner.id)
    assert profile_me["display_name"] == "Ada"
    assert profile_me["country"] == "NG"
    assert profile_me["photo"] is None

    me_after = await client.get("/api/v1/me", headers=owner_headers)
    assert me_after.json()["has_profile"] is True

    # Country is absent from another user's view until show_country is enabled.
    card_hidden = await client.get(f"/api/v1/profiles/{owner.id}", headers=viewer_headers)
    assert card_hidden.status_code == 200
    assert card_hidden.json()["country"] is None
    assert card_hidden.json()["intent"] == "want_to_talk"
    assert card_hidden.json()["photo_url"] is None
    assert card_hidden.json()["status"] is None

    async with AsyncSessionLocal.begin() as db:
        await db.execute(update(Profile).where(Profile.user_id == owner.id).values(show_country=True))

    card_visible = await client.get(f"/api/v1/profiles/{owner.id}", headers=viewer_headers)
    assert card_visible.status_code == 200
    assert card_visible.json()["country"] == "NG"

    # Replacing profile works cleanly with nullable intent and country.
    replaced = await client.put(
        "/api/v1/profile/me",
        headers=owner_headers,
        json={
            "display_name": "Ada O",
            "avatar_id": "avatar_07",
            "languages": ["en", "yo"],
            "interests": [],
            "intent": None,
            "country": None,
            "ui_language": "yo",
        },
    )
    assert replaced.status_code == 200
    assert replaced.json()["display_name"] == "Ada O"
    assert replaced.json()["intent"] is None
    assert replaced.json()["country"] is None
    assert replaced.json()["ui_language"] == "yo"


async def test_profile_validation_enforces_every_limit_and_text_check(client: httpx.AsyncClient) -> None:
    """FR-PROF-1 to FR-PROF-5: every field constraint and text check returns documented error codes."""
    _, headers = await create_user_headers()

    bad = await client.put(
        "/api/v1/profile/me",
        headers=headers,
        json={
            "display_name": "A",
            "avatar_id": "avatar_999",
            "languages": [],
            "interests": ["music", "books", "football", "study", "movies", "tech"],
            "intent": "unknown",
            "country": "ZZ",
            "ui_language": "de",
        },
    )
    assert bad.status_code == 422
    codes = {(f["field"], f["code"]) for f in bad.json()["error"]["fields"]}
    assert codes == {
        ("display_name", "profile.display_name_length"),
        ("avatar_id", "profile.unknown_avatar"),
        ("languages", "profile.languages_count"),
        ("interests", "profile.interests_count"),
        ("intent", "profile.unknown_intent"),
        ("country", "profile.unknown_country"),
        ("ui_language", "profile.unknown_ui_language"),
    }

    unknown_vals = await client.put(
        "/api/v1/profile/me",
        headers=headers,
        json={
            "display_name": "Official Admin",
            "avatar_id": "avatar_01",
            "languages": ["xx"],
            "interests": ["not_in_list"],
            "intent": None,
            "country": None,
            "ui_language": "en",
        },
    )
    assert unknown_vals.status_code == 422
    codes2 = {(f["field"], f["code"]) for f in unknown_vals.json()["error"]["fields"]}
    assert codes2 == {
        ("display_name", "text.impersonation"),
        ("languages", "profile.unknown_language"),
        ("interests", "profile.unknown_interest"),
    }

    profane = await client.put(
        "/api/v1/profile/me",
        headers=headers,
        json={
            "display_name": "shithead",
            "avatar_id": "avatar_01",
            "languages": ["en"],
            "interests": [],
            "intent": None,
            "country": None,
            "ui_language": "en",
        },
    )
    assert profane.status_code == 422
    assert profane.json()["error"]["fields"] == [{"field": "display_name", "code": "text.profanity"}]


async def test_profile_card_returns_404_for_unknown_or_banned_users(client: httpx.AsyncClient) -> None:
    """FR-PROF-4, API #17: unknown or banned users return 404 not_found."""
    target, target_headers = await create_user_headers()
    _, viewer_headers = await create_user_headers()

    assert (await client.get(f"/api/v1/profiles/{uuid4()}", headers=viewer_headers)).status_code == 404
    assert (await client.get(f"/api/v1/profiles/{target.id}", headers=viewer_headers)).status_code == 404

    await client.put(
        "/api/v1/profile/me",
        headers=target_headers,
        json={
            "display_name": "Tolu",
            "avatar_id": "avatar_07",
            "languages": ["en"],
            "interests": [],
            "intent": None,
            "country": None,
            "ui_language": "en",
        },
    )
    assert (await client.get(f"/api/v1/profiles/{target.id}", headers=viewer_headers)).status_code == 200

    async with AsyncSessionLocal.begin() as db:
        await db.execute(update(User).where(User.id == target.id).values(status="banned"))
    banned_view = await client.get(f"/api/v1/profiles/{target.id}", headers=viewer_headers)
    assert banned_view.status_code == 404
    assert banned_view.json()["error"]["code"] == "not_found"

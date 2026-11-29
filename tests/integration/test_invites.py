"""FR-AUTH-7: invite-only sign-up mode, hashed single-use invite CRUD and concurrency."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import delete, func, select

from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.utils.settings import settings
from api.v1.models.auth.auth import AuthSession, EmailCode, SignupInvite, User
from api.v1.services.auth.email import get_email_sender
from api.v1.services.auth.sessions import issue_session
from main import app

pytestmark = pytest.mark.integration


@dataclass
class CapturingSender:
    deliveries: list[tuple[str, str]] = field(default_factory=list)

    async def send_code(self, *, email: str, code: str) -> None:
        self.deliveries.append((email, code))


@pytest.fixture(autouse=True)
async def clean_auth(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(SignupInvite))
            await connection.execute(delete(AuthSession))
            await connection.execute(delete(User))
            await connection.execute(delete(EmailCode))
        keys = [key async for key in redis_client.scan_iter(match="ratelimit:otp:*")]
        if keys:
            await redis_client.delete(*keys)

    await clean()
    try:
        yield
    finally:
        await clean()


@pytest.fixture
async def harness() -> AsyncIterator[tuple[CapturingSender, httpx.AsyncClient]]:
    sender = CapturingSender()
    app.dependency_overrides[get_email_sender] = lambda: sender
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("192.0.2.20", 4321)),
            base_url="http://test",
        ) as client:
            yield sender, client
    finally:
        app.dependency_overrides.pop(get_email_sender)


async def create_user_headers(email: str | None = None) -> tuple[User, dict[str, str]]:
    address = email or f"{uuid4().hex}@example.com"
    async with AsyncSessionLocal.begin() as db:
        user = User(email_encrypted=encrypt_email(address), email_hash=keyed_hash("email", address.encode()))
        db.add(user)
        await db.flush()
        pair = await issue_session(db, user)
    return user, {"Authorization": f"Bearer {pair.access_token}"}


async def send_otp(sender: CapturingSender, client: httpx.AsyncClient, email: str) -> str:
    res = await client.post("/api/v1/auth/code", json={"email": email})
    assert res.status_code == 202, res.text
    return sender.deliveries[-1][1]


async def test_public_signup_mode_reflects_setting(
    harness: tuple[CapturingSender, httpx.AsyncClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-AUTH-7: GET /auth/signup-mode is public and reports the active mode."""
    _, client = harness
    monkeypatch.setattr(settings, "SIGNUP_MODE", "open")
    assert (await client.get("/api/v1/auth/signup-mode")).json() == {"signup_mode": "open"}

    monkeypatch.setattr(settings, "SIGNUP_MODE", "invite_only")
    assert (await client.get("/api/v1/auth/signup-mode")).json() == {"signup_mode": "invite_only"}


async def test_invite_crud_hashing_pagination_and_ownership(
    harness: tuple[CapturingSender, httpx.AsyncClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-AUTH-7: codes are returned once, stored hashed, paginated and delete-protected by owner."""
    _, client = harness
    monkeypatch.setattr(settings, "WEB_APP_URL", "https://findmetalk.example")
    _, owner_headers = await create_user_headers()
    _, other_headers = await create_user_headers()

    created_ids: list[str] = []
    for _ in range(3):
        created = await client.post("/api/v1/invites", headers=owner_headers)
        assert created.status_code == 201
        body = created.json()
        assert body["state"] == "unused"
        assert body["used_at"] is None
        assert body["link"] == f"https://findmetalk.example/join?invite={body['code']}"
        created_ids.append(body["id"])

        async with AsyncSessionLocal() as db:
            row = await db.get(SignupInvite, UUID(body["id"]))
            assert row is not None
            assert body["code"].encode() not in row.code_hash

    page1 = await client.get("/api/v1/invites?limit=2", headers=owner_headers)
    assert page1.status_code == 200
    assert len(page1.json()["items"]) == 2
    assert all("code" not in item for item in page1.json()["items"])
    assert page1.json()["next_cursor"] is not None

    page2 = await client.get(
        f"/api/v1/invites?limit=2&cursor={page1.json()['next_cursor']}", headers=owner_headers
    )
    assert page2.status_code == 200
    assert len(page2.json()["items"]) == 1
    assert page2.json()["next_cursor"] is None
    assert [i["id"] for i in page1.json()["items"] + page2.json()["items"]] == list(reversed(created_ids))

    other_delete = await client.delete(f"/api/v1/invites/{created_ids[0]}", headers=other_headers)
    assert other_delete.status_code == 404
    assert other_delete.json()["error"]["code"] == "not_found"

    deleted = await client.delete(f"/api/v1/invites/{created_ids[0]}", headers=owner_headers)
    assert (deleted.status_code, deleted.content) == (204, b"")

    deleted_again = await client.delete(f"/api/v1/invites/{created_ids[0]}", headers=owner_headers)
    assert deleted_again.status_code == 404


async def test_invite_only_blocks_new_user_without_valid_code_but_allows_existing_users(
    harness: tuple[CapturingSender, httpx.AsyncClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-AUTH-7: invite_only requires a valid unused code for new accounts; existing users need none."""
    sender, client = harness
    monkeypatch.setattr(settings, "SIGNUP_MODE", "invite_only")
    existing_email = "existing@example.com"
    _, existing_headers = await create_user_headers(existing_email)

    # Existing user signs in without any invite code.
    existing_code = await send_otp(sender, client, existing_email)
    existing_verify = await client.post(
        "/api/v1/auth/verify", json={"email": existing_email, "code": existing_code}
    )
    assert existing_verify.status_code == 200
    assert existing_verify.json()["is_new_user"] is False

    # New user without invite code is refused and nothing is created.
    new_email = "newcomer@example.com"
    otp_code = await send_otp(sender, client, new_email)
    no_invite = await client.post("/api/v1/auth/verify", json={"email": new_email, "code": otp_code})
    assert no_invite.status_code == 403
    assert no_invite.json()["error"]["code"] == "auth.invite_required"

    bad_invite = await client.post(
        "/api/v1/auth/verify",
        json={"email": new_email, "code": otp_code, "invite_code": "AAAA-BBBB-CCCC"},
    )
    assert bad_invite.status_code == 403
    assert bad_invite.json()["error"]["code"] == "auth.invite_required"

    async with AsyncSessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(User)) == 1

    # Deleted invite cannot be used.
    revoked_invite = (await client.post("/api/v1/invites", headers=existing_headers)).json()
    await client.delete(f"/api/v1/invites/{revoked_invite['id']}", headers=existing_headers)
    revoked_try = await client.post(
        "/api/v1/auth/verify",
        json={"email": new_email, "code": otp_code, "invite_code": revoked_invite["code"]},
    )
    assert revoked_try.status_code == 403

    # Valid invite succeeds and marks invite as used.
    valid_invite = (await client.post("/api/v1/invites", headers=existing_headers)).json()
    ok = await client.post(
        "/api/v1/auth/verify",
        json={"email": new_email, "code": otp_code, "invite_code": valid_invite["code"].lower()},
    )
    assert ok.status_code == 200
    assert ok.json()["is_new_user"] is True

    listing = (await client.get("/api/v1/invites", headers=existing_headers)).json()
    assert len(listing["items"]) == 1
    assert listing["items"][0]["id"] == valid_invite["id"]
    assert listing["items"][0]["state"] == "used"
    assert listing["items"][0]["used_at"] is not None

    # Reusing the same invite code for another new user is refused.
    third_email = "third@example.com"
    third_otp = await send_otp(sender, client, third_email)
    reused = await client.post(
        "/api/v1/auth/verify",
        json={"email": third_email, "code": third_otp, "invite_code": valid_invite["code"]},
    )
    assert reused.status_code == 403
    assert reused.json()["error"]["code"] == "auth.invite_required"


async def test_single_use_invite_cannot_be_claimed_by_two_concurrent_signups(
    harness: tuple[CapturingSender, httpx.AsyncClient], monkeypatch: pytest.MonkeyPatch
) -> None:
    """FR-AUTH-7: concurrent sign-ups with one invite admit exactly one new user."""
    sender, client = harness
    monkeypatch.setattr(settings, "SIGNUP_MODE", "invite_only")
    _, host_headers = await create_user_headers()
    invite = (await client.post("/api/v1/invites", headers=host_headers)).json()

    code_a = await send_otp(sender, client, "race-a@example.com")
    code_b = await send_otp(sender, client, "race-b@example.com")
    res_a, res_b = await asyncio.gather(
        client.post(
            "/api/v1/auth/verify",
            json={"email": "race-a@example.com", "code": code_a, "invite_code": invite["code"]},
        ),
        client.post(
            "/api/v1/auth/verify",
            json={"email": "race-b@example.com", "code": code_b, "invite_code": invite["code"]},
        ),
    )
    assert sorted([res_a.status_code, res_b.status_code]) == [200, 403]
    async with AsyncSessionLocal() as db:
        assert await db.scalar(select(func.count()).select_from(User)) == 2

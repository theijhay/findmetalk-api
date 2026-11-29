"""FR-AUTH-6, SAFE-7: blocking or flagging disposable email domains on sign-up."""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from uuid import UUID

import httpx
import pytest
from sqlalchemy import delete, func, select

from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.utils.settings import settings
from api.v1.models.auth.auth import AuthSession, EmailCode, User
from api.v1.services.auth.email import get_email_sender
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
async def sender_and_client() -> AsyncIterator[tuple[CapturingSender, httpx.AsyncClient]]:
    sender = CapturingSender()
    app.dependency_overrides[get_email_sender] = lambda: sender
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("192.0.2.10", 4321)),
            base_url="http://test",
        ) as client:
            yield sender, client
    finally:
        app.dependency_overrides.pop(get_email_sender)


async def test_block_mode_refuses_disposable_domains_without_sending_code(
    sender_and_client: tuple[CapturingSender, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-AUTH-6, SAFE-7: listed domains receive 422 auth.email_not_allowed with no OTP sent."""
    sender, client = sender_and_client
    monkeypatch.setattr(settings, "DISPOSABLE_EMAIL_MODE", "block")

    for address in ("throwaway@mailinator.com", "throwaway@sub.yopmail.com"):
        response = await client.post("/api/v1/auth/code", json={"email": address})
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "validation_failed"
        assert response.json()["error"]["fields"] == [{"field": "email", "code": "auth.email_not_allowed"}]

    assert sender.deliveries == []
    async with AsyncSessionLocal() as session:
        assert await session.scalar(select(func.count()).select_from(EmailCode)) == 0


async def test_flag_mode_allows_signup_and_sets_moderator_only_flag(
    sender_and_client: tuple[CapturingSender, httpx.AsyncClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-AUTH-6, SAFE-7: flag mode permits sign-up and stores disposable_email without exposing it."""
    sender, client = sender_and_client
    monkeypatch.setattr(settings, "DISPOSABLE_EMAIL_MODE", "flag")

    send_res = await client.post("/api/v1/auth/code", json={"email": "new@mailinator.com"})
    assert send_res.status_code == 202
    assert len(sender.deliveries) == 1
    _, code = sender.deliveries[-1]

    verify_res = await client.post("/api/v1/auth/verify", json={"email": "new@mailinator.com", "code": code})
    assert verify_res.status_code == 200
    body = verify_res.json()
    assert "flags" not in body["user"]

    me_res = await client.get("/api/v1/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me_res.status_code == 200
    assert "flags" not in me_res.json()

    async with AsyncSessionLocal() as session:
        user = await session.get(User, UUID(body["user"]["id"]))
        assert user is not None
        assert user.flags == ["disposable_email"]


async def test_custom_domain_list_file_blocks_added_domain(
    sender_and_client: tuple[CapturingSender, httpx.AsyncClient],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-AUTH-6: a custom domain file governs blocking without code changes."""
    sender, client = sender_and_client
    domains_file = tmp_path / "disposable_domains.txt"
    domains_file.write_text("custom-temp.example\n", encoding="utf-8")
    monkeypatch.setattr(settings, "DISPOSABLE_EMAIL_MODE", "block")
    monkeypatch.setattr(settings, "DISPOSABLE_EMAIL_DOMAINS_PATH", str(domains_file))

    blocked = await client.post("/api/v1/auth/code", json={"email": "u@custom-temp.example"})
    assert blocked.status_code == 422
    assert blocked.json()["error"]["fields"] == [{"field": "email", "code": "auth.email_not_allowed"}]

    allowed = await client.post("/api/v1/auth/code", json={"email": "u@regular.example"})
    assert allowed.status_code == 202
    assert len(sender.deliveries) == 1

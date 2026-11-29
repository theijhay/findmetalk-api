"""SAFE-3, SAFE-1, FR-CALL-8, TR-7: reports, immediate reporter block, call end and underage suspension."""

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
from api.v1.models.safety.report import Report
from api.v1.schemas.admin.audit import AuditAction
from api.v1.services.auth.sessions import issue_session
from main import app

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
async def clean_reports(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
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
    yield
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


async def test_report_creates_block_ends_call_with_reason_reported_and_writes_audit() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        alice_id, alice_token = await _make_open_user(client, display_name="Alice")
        bob_id, bob_token = await _make_open_user(client, display_name="Bob")

        alice_headers = {"Authorization": f"Bearer {alice_token}"}
        bob_headers = {"Authorization": f"Bearer {bob_token}"}

        # Self-report and missing user checks.
        assert (
            await client.post(
                "/api/v1/reports",
                headers=alice_headers,
                json={"reported_user_id": str(alice_id), "reason": "harassment"},
            )
        ).status_code == 422
        assert (
            await client.post(
                "/api/v1/reports",
                headers=alice_headers,
                json={"reported_user_id": str(uuid4()), "reason": "harassment"},
            )
        ).status_code == 404
        assert (
            await client.post(
                "/api/v1/reports",
                headers=alice_headers,
                json={"reported_user_id": str(bob_id), "reason": "harassment", "note": "x" * 1001},
            )
        ).status_code == 422

        # Start a live call between Alice and Bob.
        req = await client.post(
            "/api/v1/call-requests",
            headers=alice_headers,
            json={"callee_id": str(bob_id), "source": "browse"},
        )
        assert req.status_code == 201
        accepted = await client.post(
            f"/api/v1/call-requests/{req.json()['id']}/accept",
            headers=bob_headers,
        )
        assert accepted.status_code == 200
        call_id = accepted.json()["call"]["id"]

        # Alice reports Bob mid-call.
        resp = await client.post(
            "/api/v1/reports",
            headers=alice_headers,
            json={
                "reported_user_id": str(bob_id),
                "reason": "harassment",
                "note": "Kept insulting me after I asked to stop.",
                "call_id": call_id,
            },
        )
        assert resp.status_code == 201
        report_id = UUID(resp.json()["id"])

        async with AsyncSessionLocal() as db:
            report = await db.get(Report, report_id)
            block = await db.scalar(
                select(Block).where(Block.blocker_id == alice_id, Block.blocked_id == bob_id)
            )
            call_row = await db.get(Call, UUID(call_id))
            bob_user = await db.get(User, bob_id)
            report_audits = list(
                (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.action == AuditAction.REPORT_CREATED.value,
                            AuditLog.target_id == report_id,
                        )
                    )
                ).all()
            )
        assert report is not None
        assert report.priority == "normal"
        assert report.status == "open"
        assert report.note == "Kept insulting me after I asked to stop."
        assert block is not None
        assert block.source == "report"
        assert call_row is not None
        assert call_row.ended_at is not None
        assert call_row.end_reason == "reported"
        assert bob_user is not None
        assert bob_user.status == "active"
        assert len(report_audits) == 1


async def test_underage_report_suspends_immediately_and_sets_high_priority() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        _alice_id, alice_token = await _make_open_user(client, display_name="Alice")
        bob_id, bob_token = await _make_open_user(client, display_name="Bob")
        carol_id, carol_token = await _make_open_user(client, display_name="Carol")

        alice_headers = {"Authorization": f"Bearer {alice_token}"}
        bob_headers = {"Authorization": f"Bearer {bob_token}"}
        carol_headers = {"Authorization": f"Bearer {carol_token}"}

        # Self-harm concern gets high priority without suspending.
        sh_resp = await client.post(
            "/api/v1/reports",
            headers=alice_headers,
            json={"reported_user_id": str(carol_id), "reason": "self_harm_concern"},
        )
        assert sh_resp.status_code == 201
        async with AsyncSessionLocal() as db:
            sh_report = await db.get(Report, UUID(sh_resp.json()["id"]))
            carol_user = await db.get(User, carol_id)
        assert sh_report is not None
        assert sh_report.priority == "high"
        assert carol_user is not None
        assert carol_user.status == "active"

        # Underage report suspends Bob immediately, closes presence, blocks normal routes.
        underage = await client.post(
            "/api/v1/reports",
            headers=carol_headers,
            json={"reported_user_id": str(bob_id), "reason": "underage"},
        )
        assert underage.status_code == 201
        underage_id = UUID(underage.json()["id"])

        async with AsyncSessionLocal() as db:
            u_report = await db.get(Report, underage_id)
            bob_user = await db.get(User, bob_id)
            susp_audits = list(
                (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.action == AuditAction.USER_SUSPENDED.value,
                            AuditLog.target_id == bob_id,
                        )
                    )
                ).all()
            )
        assert u_report is not None
        assert u_report.priority == "high"
        assert bob_user is not None
        assert bob_user.status == "suspended"
        assert len(susp_audits) == 1

        # Bob is blocked from normal routes with 403 account.suspended and removed from cloud.
        bob_profile = await client.get("/api/v1/profile/me", headers=bob_headers)
        assert bob_profile.status_code == 403
        assert bob_profile.json()["error"]["code"] == "account.suspended"
        assert await redis_client.exists(f"presence:{bob_id}") == 0

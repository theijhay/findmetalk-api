"""SAFE-4, Spec 11.3: distinct-reporter auto-suspension, WS account.suspended close and priority alerts."""

import asyncio
import json
import socket
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import uvicorn
from sqlalchemy import delete, select, update
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from api.core.actor import SYSTEM
from api.core.auth_crypto import encrypt_email, keyed_hash
from api.core.redis_client import redis_client
from api.db.database import AsyncSessionLocal, engine
from api.utils.settings import settings
from api.v1.models.admin.audit import AuditLog
from api.v1.models.auth.auth import AuthSession, User
from api.v1.models.calls.call import Call
from api.v1.models.calls.call_request import CallRequest
from api.v1.models.profiles.profile import Profile
from api.v1.models.safety.block import Block
from api.v1.models.safety.moderation_action import ModerationAction
from api.v1.models.safety.report import Report
from api.v1.schemas.admin.audit import AuditAction
from api.v1.schemas.admin.config import ConfigKey
from api.v1.services.admin.config import set_config
from api.v1.services.auth.sessions import issue_session
from api.v1.services.safety import auto_moderation
from main import app

pytestmark = pytest.mark.integration


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = asyncio.Event()

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self.ready.set()


class _FakeAlertSender:
    def __init__(self) -> None:
        self.alerts: list[dict[str, str]] = []

    async def send_priority_report_alert(
        self,
        *,
        to_email: str,
        report_id: UUID,
        reason: str,
        priority: str,
    ) -> None:
        self.alerts.append(
            {
                "to_email": to_email,
                "report_id": str(report_id),
                "reason": reason,
                "priority": priority,
            }
        )


@pytest.fixture(autouse=True)
async def clean_auto_moderation(migrated_database: None) -> AsyncIterator[None]:
    async def clean() -> None:
        async with engine.begin() as connection:
            await connection.execute(delete(ModerationAction))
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
        await set_config(db, ConfigKey.AUTOFLAG_REPORTER_THRESHOLD, 3, actor=SYSTEM)
        await set_config(db, ConfigKey.AUTOFLAG_WINDOW_HOURS, 24, actor=SYSTEM)
    await redis_client.delete(
        f"config:{ConfigKey.AUTOFLAG_REPORTER_THRESHOLD.value}",
        f"config:{ConfigKey.AUTOFLAG_WINDOW_HOURS.value}",
    )
    yield
    async with AsyncSessionLocal.begin() as db:
        await set_config(db, ConfigKey.AUTOFLAG_REPORTER_THRESHOLD, 3, actor=SYSTEM)
        await set_config(db, ConfigKey.AUTOFLAG_WINDOW_HOURS, 24, actor=SYSTEM)
    await redis_client.delete(
        f"config:{ConfigKey.AUTOFLAG_REPORTER_THRESHOLD.value}",
        f"config:{ConfigKey.AUTOFLAG_WINDOW_HOURS.value}",
    )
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


async def test_distinct_reporters_in_window_trigger_suspension_and_ws_event() -> None:
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = _Server(config)
    serve_task = asyncio.create_task(server.serve())
    await asyncio.wait_for(server.ready.wait(), timeout=5.0)
    try:
        base_url = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=base_url) as client:
            target_id, target_token = await _make_open_user(client, display_name="Target")
            r1_id, r1_token = await _make_open_user(client, display_name="RepOne")
            _r2_id, r2_token = await _make_open_user(client, display_name="RepTwo")
            _r3_id, r3_token = await _make_open_user(client, display_name="RepThree")
            partner_id, partner_token = await _make_open_user(client, display_name="Partner")

            target_headers = {"Authorization": f"Bearer {target_token}"}
            r1_headers = {"Authorization": f"Bearer {r1_token}"}
            r2_headers = {"Authorization": f"Bearer {r2_token}"}
            r3_headers = {"Authorization": f"Bearer {r3_token}"}
            partner_headers = {"Authorization": f"Bearer {partner_token}"}

            # Put target in an active call with Partner so we verify end_reason="admin".
            req = await client.post(
                "/api/v1/call-requests",
                headers=partner_headers,
                json={"callee_id": str(target_id), "source": "browse"},
            )
            assert req.status_code == 201
            accepted = await client.post(
                f"/api/v1/call-requests/{req.json()['id']}/accept",
                headers=target_headers,
            )
            assert accepted.status_code == 200
            call_id = UUID(accepted.json()["call"]["id"])

            # Connect Target over WebSocket.
            ticket = (await client.post("/api/v1/ws/tickets", headers=target_headers)).json()["ticket"]
            async with connect(f"ws://127.0.0.1:{port}/api/v1/ws") as ws:
                await ws.send(json.dumps({"event": "auth", "v": 1, "data": {"ticket": ticket}}))
                ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                assert ready["event"] == "session.ready"

                # Repeated reports from RepOne do NOT count twice toward threshold=3.
                for _ in range(3):
                    resp = await client.post(
                        "/api/v1/reports",
                        headers=r1_headers,
                        json={"reported_user_id": str(target_id), "reason": "harassment"},
                    )
                    assert resp.status_code == 201

                async with AsyncSessionLocal() as db:
                    target_user = await db.get(User, target_id)
                assert target_user is not None
                assert target_user.status == "active"

                # Second distinct reporter -> still under threshold=3.
                resp2 = await client.post(
                    "/api/v1/reports",
                    headers=r2_headers,
                    json={"reported_user_id": str(target_id), "reason": "scam"},
                )
                assert resp2.status_code == 201
                async with AsyncSessionLocal() as db:
                    target_user = await db.get(User, target_id)
                assert target_user is not None
                assert target_user.status == "active"

                # Third distinct reporter -> triggers automatic suspension!
                resp3 = await client.post(
                    "/api/v1/reports",
                    headers=r3_headers,
                    json={"reported_user_id": str(target_id), "reason": "hate"},
                )
                assert resp3.status_code == 201

                # Target receives account.suspended over WS and socket closes with 4003.
                suspended_event: dict[str, Any] | None = None
                close_code: int | None = None
                for _ in range(20):
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=3.0)
                    except ConnectionClosed as exc:
                        close_code = exc.rcvd.code if exc.rcvd is not None else None
                        break
                    frame = json.loads(raw)
                    if frame["event"] == "account.suspended":
                        suspended_event = frame
                if close_code is None:
                    with pytest.raises(ConnectionClosed) as exc_info:
                        await asyncio.wait_for(ws.recv(), timeout=3.0)
                    rcvd = exc_info.value.rcvd
                    close_code = rcvd.code if rcvd is not None else None

            assert suspended_event is not None
            action_id = UUID(str(suspended_event["data"]["moderation_action_id"]))
            assert close_code == 4003

            async with AsyncSessionLocal() as db:
                target_user = await db.get(User, target_id)
                action = await db.get(ModerationAction, action_id)
                call_row = await db.get(Call, call_id)
                audits = list(
                    (
                        await db.scalars(
                            select(AuditLog).where(
                                AuditLog.action == AuditAction.USER_SUSPENDED.value,
                                AuditLog.target_id == target_id,
                            )
                        )
                    ).all()
                )
            assert target_user is not None
            assert target_user.status == "suspended"
            assert action is not None
            assert action.action == "suspend"
            assert action.user_id == target_id
            assert action.moderator_id is None
            assert call_row is not None
            assert call_row.ended_at is not None
            assert call_row.end_reason == "admin"
            assert len(audits) == 1
            assert await redis_client.exists(f"presence:{target_id}") == 0
            # Keep unused ids clearly referenced.
            assert r1_id != partner_id
    finally:
        server.should_exit = True
        await serve_task


async def test_reports_outside_window_ignored_and_priority_alert_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sender = _FakeAlertSender()
    monkeypatch.setattr(auto_moderation, "get_alert_email_sender", lambda: fake_sender)
    monkeypatch.setattr(settings, "MODERATION_ALERT_EMAIL", "mod-alerts@example.com")
    async with AsyncSessionLocal.begin() as db:
        await set_config(db, ConfigKey.AUTOFLAG_REPORTER_THRESHOLD, 2, actor=SYSTEM)
        await set_config(db, ConfigKey.AUTOFLAG_WINDOW_HOURS, 6, actor=SYSTEM)
    await redis_client.delete(
        f"config:{ConfigKey.AUTOFLAG_REPORTER_THRESHOLD.value}",
        f"config:{ConfigKey.AUTOFLAG_WINDOW_HOURS.value}",
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        target_id, _target_token = await _make_open_user(client, display_name="Target")
        _r1_id, r1_token = await _make_open_user(client, display_name="OldRep")
        _r2_id, r2_token = await _make_open_user(client, display_name="NewRep")
        _r3_id, r3_token = await _make_open_user(client, display_name="HighRep")

        # First report backdated outside 6-hour window -> does not trigger normal alert.
        old_resp = await client.post(
            "/api/v1/reports",
            headers={"Authorization": f"Bearer {r1_token}"},
            json={"reported_user_id": str(target_id), "reason": "harassment"},
        )
        assert old_resp.status_code == 201
        assert fake_sender.alerts == []

        async with AsyncSessionLocal.begin() as db:
            await db.execute(
                update(Report)
                .where(Report.id == UUID(old_resp.json()["id"]))
                .values(created_at=datetime.now(UTC) - timedelta(hours=10))
            )

        # Second distinct reporter inside window -> total in window is 1 (< 2), no suspension.
        new_resp = await client.post(
            "/api/v1/reports",
            headers={"Authorization": f"Bearer {r2_token}"},
            json={"reported_user_id": str(target_id), "reason": "scam"},
        )
        assert new_resp.status_code == 201
        async with AsyncSessionLocal() as db:
            target_user = await db.get(User, target_id)
        assert target_user is not None
        assert target_user.status == "active"

        # High-priority self_harm_concern report triggers moderator alert email (and hits threshold=2).
        high_resp = await client.post(
            "/api/v1/reports",
            headers={"Authorization": f"Bearer {r3_token}"},
            json={"reported_user_id": str(target_id), "reason": "self_harm_concern"},
        )
        assert high_resp.status_code == 201
        assert len(fake_sender.alerts) == 1
        assert fake_sender.alerts[0]["to_email"] == "mod-alerts@example.com"
        assert fake_sender.alerts[0]["report_id"] == high_resp.json()["id"]
        assert fake_sender.alerts[0]["reason"] == "self_harm_concern"
        assert fake_sender.alerts[0]["priority"] == "high"
